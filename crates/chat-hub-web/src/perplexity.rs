//! A single owner-controlled web session. Polling observes a job, never starts
//! or retries a prompt. Saving continues if the PWA is suspended or closed.
use crate::{check_bridge_access, has_read_access, live::Live, random_secret, WebState};
use axum::{
    body::Bytes,
    extract::{Path, State},
    http::{HeaderMap, StatusCode},
    Json,
};
use chat_hub_runtime::service::ObservationWriter;
use chat_hub_store::store::{GraphNode, Observation};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use std::{collections::HashMap, sync::Arc};
use tokio::sync::{Mutex, Notify};

pub const PARSER: &str = "perplexity-web-v2";

#[derive(Clone, Copy, Serialize)]
struct Progress {
    state: &'static str,
    discovered: usize,
    saved: usize,
    failed: usize,
}

pub struct Capture {
    writer: ObservationWriter,
    job: Mutex<Option<Job>>,
    history: Mutex<Progress>,
    refresh: Notify,
}

struct Job {
    id: String,
    status: Value,
    running: bool,
}

impl Capture {
    pub fn new(writer: ObservationWriter) -> Self {
        Self {
            writer,
            job: Mutex::new(None),
            history: Mutex::new(Progress::starting()),
            refresh: Notify::new(),
        }
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Request {
    slug: Option<String>,
    text: Option<String>,
    options: Option<ChatOptions>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct ChatOptions {
    mode: String,
    model: String,
    files: Vec<Attachment>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Attachment {
    name: String,
    data: String,
}

fn model_label(s: &str) -> bool {
    s.starts_with(char::is_alphanumeric)
        && s.chars().count() <= 80
        && s.chars()
            .all(|c| c.is_alphanumeric() || " .()+/-_".contains(c))
}

impl ChatOptions {
    fn valid(&self) -> bool {
        matches!(
            self.mode.as_str(),
            "search" | "learn" | "council" | "research"
        ) && (self.model.is_empty() || (self.mode == "search" && model_label(&self.model)))
            && self.files.len() <= 3
            && self.files.iter().all(|file| {
                (1..=160).contains(&file.name.chars().count())
                    && !file.name.contains(['/', '\\', ':'])
                    && !file.name.chars().any(char::is_control)
                    && !file.data.is_empty()
                    && file.data.len().is_multiple_of(4)
                    && file
                        .data
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"+/=".contains(&b))
            })
            && self
                .files
                .iter()
                .map(|file| {
                    file.data.len() / 4 * 3
                        - file
                            .data
                            .chars()
                            .rev()
                            .take(2)
                            .take_while(|c| *c == '=')
                            .count()
                })
                .sum::<usize>()
                <= 8 * 1024 * 1024
    }
}

fn valid_slug(slug: &str) -> bool {
    (1..=200).contains(&slug.len())
        && !slug.starts_with('.')
        && !slug.contains("..")
        && slug
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}

impl Request {
    fn valid(&self) -> bool {
        self.slug.as_deref().is_none_or(valid_slug)
            && self
                .options
                .as_ref()
                .is_none_or(|o| self.slug.is_none() && o.valid())
            && match &self.text {
                Some(text) => !text.trim().is_empty() && text.len() <= 32768,
                None => self.slug.is_some(), // capture an existing thread without sending
            }
    }
}

/// Only the authenticated owner can operate the browser's email sign-in.
/// Never return provider HTML, storage, submitted data or upstream exceptions.
pub async fn session(
    State(state): State<WebState>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, StatusCode> {
    check_bridge_access(&state, &headers)?;
    let live = state
        .live
        .filter(|l| l.perplexity.is_some())
        .ok_or(StatusCode::NOT_FOUND)?;
    if body.len() > 1024 {
        return Err(StatusCode::PAYLOAD_TOO_LARGE);
    }
    let payload: Value = serde_json::from_slice(&body).map_err(|_| StatusCode::BAD_REQUEST)?;
    if !matches!(payload["action"].as_str(), Some("check" | "email" | "code")) {
        return Err(StatusCode::BAD_REQUEST);
    }
    let (200, reply) = live
        .request("POST", "/perplexity/session", &body)
        .await
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?
    else {
        return Err(StatusCode::SERVICE_UNAVAILABLE);
    };
    let result: Value = serde_json::from_slice(&reply).map_err(|_| StatusCode::BAD_GATEWAY)?;
    const STATES: &[&str] = &[
        "connected",
        "needs_sign_in",
        "code",
        "retry_code",
        "cooldown",
        "invalid",
        "busy",
    ];
    let name = result["state"]
        .as_str()
        .filter(|s| STATES.contains(s))
        .unwrap_or("unavailable");
    if name == "connected" && payload["action"] == "code" {
        if let Some(capture) = &live.perplexity {
            capture.refresh.notify_one();
        }
    }
    Ok(Json(json!({"state":name})))
}

fn public_options(result: &Value) -> Value {
    if result["state"] != "ready" {
        return json!({"state": "unavailable"});
    }
    let models: Vec<_> = result["models"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .filter(|s| model_label(s))
        .take(32)
        .collect();
    let selected = result["selected"].as_str().filter(|s| models.contains(s));
    let modes: Vec<_> = result["modes"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .filter(|s| matches!(*s, "learn" | "council" | "research"))
        .collect();
    json!({"state":"ready","models":models,"selected":selected,"modes":modes,"files":result["files"] == true})
}

pub async fn options(
    State(state): State<WebState>,
    headers: HeaderMap,
) -> Result<Json<Value>, StatusCode> {
    check_bridge_access(&state, &headers)?;
    let live = state
        .live
        .filter(|l| l.perplexity.is_some())
        .ok_or(StatusCode::NOT_FOUND)?;
    let (200, reply) = live
        .request("GET", "/perplexity/options", b"")
        .await
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?
    else {
        return Err(StatusCode::SERVICE_UNAVAILABLE);
    };
    let result = serde_json::from_slice(&reply).map_err(|_| StatusCode::BAD_GATEWAY)?;
    Ok(Json(public_options(&result)))
}

pub async fn submit(
    State(state): State<WebState>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<(StatusCode, Json<Value>), StatusCode> {
    check_bridge_access(&state, &headers)?;
    let live = state.live.ok_or(StatusCode::NOT_FOUND)?;
    let capture = live.perplexity.as_ref().ok_or(StatusCode::NOT_FOUND)?;
    let request: Request = serde_json::from_slice(&body).map_err(|_| StatusCode::BAD_REQUEST)?;
    if !request.valid() {
        return Err(StatusCode::BAD_REQUEST);
    }
    let id = random_secret().map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;
    {
        let mut job = capture.job.lock().await;
        if job.as_ref().is_some_and(|j| j.running) {
            return Err(StatusCode::CONFLICT);
        }
        *job = Some(Job {
            id: id.clone(),
            running: true,
            status: json!({"state":"waiting","stage":"accepted"}),
        });
    }
    let response = json!({"job_id":id});
    tokio::spawn(async move {
        let capture = live.perplexity.as_ref().unwrap();
        let outcome = tokio::time::timeout(
            Duration::from_secs(
                if request.options.as_ref().is_some_and(|o| o.mode != "search") {
                    930
                } else {
                    270
                },
            ),
            collect(&live, capture, &id, request),
        )
        .await
        .ok()
        .flatten()
        .unwrap_or_else(|| json!({"state":"error"}));
        *capture.job.lock().await = Some(Job {
            id,
            running: false,
            status: outcome,
        });
    });
    Ok((StatusCode::ACCEPTED, Json(response)))
}

pub async fn progress(
    State(state): State<WebState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, StatusCode> {
    if !has_read_access(&state, &headers) {
        return Err(StatusCode::UNAUTHORIZED);
    }
    let capture = state
        .live
        .as_ref()
        .and_then(|l| l.perplexity.as_ref())
        .ok_or(StatusCode::NOT_FOUND)?;
    let job = capture.job.lock().await;
    let current = job
        .as_ref()
        .filter(|j| j.id == id)
        .ok_or(StatusCode::NOT_FOUND)?;
    Ok(Json(current.status.clone()))
}

// Forward only known progress codes and the current answer. Browser responses
// may include other information belonging exclusively to the server.
fn public_progress(result: &Value) -> Option<Value> {
    let stage = result["stage"].as_str().unwrap_or_default();
    match result["state"].as_str()? {
        "waiting" => {
            let stage = match stage {
                "opening" | "opening_thread" | "checking_session" | "reading_thread"
                | "configuring" | "uploading" | "sending" | "submitted" | "searching"
                | "reading_sources" | "writing" => stage,
                _ => "accepted",
            };
            Some(json!({"state":"waiting","stage":stage}))
        }
        "streaming" => {
            let answer = result["answer"].as_str()?;
            if answer.len() > 2_000_000 {
                return None;
            }
            let stage = if stage == "confirming" {
                "confirming"
            } else {
                "writing"
            };
            Some(json!({"state":"streaming","stage":stage,"answer":answer}))
        }
        _ => None,
    }
}

async fn collect(live: &Live, capture: &Capture, id: &str, mut request: Request) -> Option<Value> {
    let path = format!("/perplexity/{id}");
    let payload = serde_json::to_vec(&request).ok()?;
    request.options = None;
    let (202, _) = live.request("POST", &path, &payload).await.ok()? else {
        return None;
    };
    drop(payload);
    loop {
        tokio::time::sleep(Duration::from_millis(300)).await;
        let (200, body) = live.request("GET", &path, b"").await.ok()? else {
            return None;
        };
        let result: Value = serde_json::from_slice(&body).ok()?;
        match result["state"].as_str()? {
            "waiting" | "streaming" => {
                capture.job.lock().await.as_mut()?.status = public_progress(&result)?;
            }
            "needs_sign_in" => return Some(json!({"state":"needs_sign_in"})),
            state @ ("options_unavailable" | "upload_failed") => {
                return Some(json!({"state":state}))
            }
            "done" => {
                let observation = normalize(&request, &result)?;
                let answer = &result["turns"].as_array()?.last()?[1];
                capture.job.lock().await.as_mut()?.status =
                    json!({"state":"saving","stage":"saving","answer":answer});
                let conversation = capture.writer.save(observation).await?;
                return Some(json!({"state":"done","conversation_id":conversation}));
            }
            _ => return None,
        }
    }
}

fn normalize(request: &Request, result: &Value) -> Option<Observation> {
    let slug = result["slug"].as_str()?;
    if !valid_slug(slug) || request.slug.as_deref().is_some_and(|s| s != slug) {
        return None;
    }
    let turns = result["turns"].as_array()?;
    if turns.is_empty() || turns.len() > 256 {
        return None;
    }
    let mut parent = None;
    let mut graph = Vec::new();
    let mut unanswered = false;
    for (i, turn) in turns.iter().enumerate() {
        if turn.as_array()?.len() != 2 {
            return None;
        }
        for (index, role) in ["user", "assistant"].iter().enumerate() {
            // Some library entries have a question but no provider answer.
            // Preserve the question without creating a fake assistant node.
            if index == 1 && turn[index].is_null() {
                if request.text.is_some() && i + 1 == turns.len() {
                    return None;
                }
                unanswered = true;
                continue;
            }
            let text = turn[index].as_str()?;
            if text.trim().is_empty() {
                return None;
            }
            let key = format!("{i}-{role}");
            graph.push(GraphNode {
                source_node_id: key.clone(),
                source_message_id: Some(key.clone()),
                parent_id: parent,
                role: Some(role.to_string()),
                parts: vec![json!(text)],
                author: None,
                create_time: result["times"][i].as_f64().map(|t| json!(t)),
            });
            parent = Some(key);
        }
    }
    if let Some(sent) = &request.text {
        if !sent
            .split_whitespace()
            .eq(turns.last()?[0].as_str()?.split_whitespace())
        {
            return None;
        }
    }
    Some(Observation {
        provider: "perplexity".into(),
        account_scope: "perplexity-web".into(),
        source_id: slug.into(),
        url: Some(format!("https://www.perplexity.ai/search/{slug}")),
        title: result["title"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or(turns[0][0].as_str()?)
            .chars()
            .take(120)
            .collect(),
        current_node: parent,
        graph,
        raw_payload: json!({"slug":slug,"turns":turns,"update_time":result["updated"]}),
        source_time: None,
        observed_ms: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .ok()?
            .as_millis() as i64,
        parser: PARSER.into(),
        completeness: if unanswered {
            "unanswered"
        } else if result["times"].is_array() {
            "transcript"
        } else {
            "rendered"
        }
        .into(),
    })
}

impl Progress {
    fn starting() -> Self {
        Self {
            state: "listing",
            discovered: 0,
            saved: 0,
            failed: 0,
        }
    }
}

pub async fn history_status(
    State(state): State<WebState>,
    headers: HeaderMap,
) -> Result<Json<Value>, StatusCode> {
    if !has_read_access(&state, &headers) {
        return Err(StatusCode::UNAUTHORIZED);
    }
    let capture = state
        .live
        .as_ref()
        .and_then(|l| l.perplexity.as_ref())
        .ok_or(StatusCode::NOT_FOUND)?;
    let progress = *capture.history.lock().await;
    Ok(Json(json!(progress)))
}

pub async fn refresh(
    State(state): State<WebState>,
    headers: HeaderMap,
) -> Result<Json<Value>, StatusCode> {
    check_bridge_access(&state, &headers)?;
    let capture = state
        .live
        .as_ref()
        .and_then(|l| l.perplexity.as_ref())
        .ok_or(StatusCode::NOT_FOUND)?;
    let mut progress = capture.history.lock().await;
    if !matches!(progress.state, "listing" | "saving") {
        *progress = Progress::starting();
        capture.refresh.notify_one();
    }
    Ok(Json(json!(*progress)))
}

async fn read_library(live: &Live, body: Value) -> Result<Value, &'static str> {
    let (200, data) = live
        .request("POST", "/perplexity/history", body.to_string().as_bytes())
        .await
        .map_err(|_| "unavailable")?
    else {
        return Err("unavailable");
    };
    let result: Value = serde_json::from_slice(&data).map_err(|_| "unavailable")?;
    match result["state"].as_str() {
        Some("needs_sign_in") => Err("needs_sign_in"),
        Some("unavailable") => Err("unavailable"),
        _ => Ok(result),
    }
}

#[derive(Deserialize)]
struct Item {
    slug: String,
    revision: Option<String>,
    count: usize,
}

async fn inventory(live: &Live, capture: &Capture) -> Result<Vec<Item>, &'static str> {
    let mut items = Vec::new();
    let mut seen = std::collections::HashSet::new();
    // The reported total can be capped, and filtered pages can be short.
    // Reconcile both directions plus pinned threads, stopping at an empty page.
    for order in ["newest", "oldest", "pinned"] {
        let mut offset = 0;
        let mut last = None;
        loop {
            let mut page = read_library(live, json!({"order":order,"offset":offset})).await?;
            let rows: Vec<Item> =
                serde_json::from_value(page["items"].take()).map_err(|_| "incomplete")?;
            if rows.is_empty() {
                break;
            }
            if last.as_ref() == Some(&rows[0].slug) || offset >= 1_000_000 {
                return Err("incomplete");
            }
            last = Some(rows[0].slug.clone());
            for item in rows {
                if !valid_slug(&item.slug) {
                    return Err("incomplete");
                }
                if seen.insert(item.slug.clone()) {
                    items.push(item);
                }
            }
            capture.history.lock().await.discovered = items.len();
            if order == "pinned" {
                break;
            }
            offset += 50;
            tokio::time::sleep(Duration::from_millis(500)).await;
        }
    }
    Ok(items)
}

async fn import_thread(live: &Live, capture: &Capture, item: &Item) -> Result<(), &'static str> {
    let result = read_library(live, json!({"slug":item.slug})).await?;
    let request = Request {
        slug: Some(item.slug.clone()),
        options: None,
        text: None,
    };
    let mut observation = normalize(&request, &result).ok_or("incomplete")?;
    if observation
        .graph
        .iter()
        .filter(|n| n.role.as_deref() == Some("user"))
        .count()
        < item.count
    {
        return Err("incomplete");
    }
    observation.source_time.clone_from(&item.revision);
    capture
        .writer
        .save(observation)
        .await
        .ok_or("write_failed")?;
    Ok(())
}

async fn sweep(
    live: &Live,
    capture: &Capture,
    revisions: &mut HashMap<String, String>,
) -> Result<(), &'static str> {
    *capture.history.lock().await = Progress::starting();
    let items = inventory(live, capture).await?;
    capture.history.lock().await.state = "saving";
    let mut consecutive_errors = 0;
    for item in items {
        if item.revision.is_none() || revisions.get(&item.slug) != item.revision.as_ref() {
            tokio::time::sleep(Duration::from_millis(750)).await;
            match import_thread(live, capture, &item).await {
                Ok(()) => {
                    consecutive_errors = 0;
                    if let Some(revision) = item.revision {
                        revisions.insert(item.slug, revision);
                    }
                }
                Err(reason) => {
                    capture.history.lock().await.failed += 1;
                    consecutive_errors += 1;
                    if reason == "needs_sign_in" || consecutive_errors >= 3 {
                        return Err(reason);
                    }
                    continue;
                }
            }
        }
        capture.history.lock().await.saved += 1;
    }
    Ok(())
}

pub async fn sync(live: Arc<Live>, mut revisions: HashMap<String, String>) {
    let Some(capture) = &live.perplexity else {
        return;
    };
    let mut retry = 10;
    loop {
        let outcome = sweep(&live, capture, &mut revisions).await;
        let mut progress = capture.history.lock().await;
        progress.state = match outcome {
            Err(reason) => reason,
            Ok(()) if progress.failed > 0 => "incomplete",
            Ok(()) => "complete",
        };
        let delay = match progress.state {
            "complete" => {
                retry = 10;
                3600
            }
            "needs_sign_in" => 300,
            _ => {
                let delay = retry;
                retry = (retry * 2).min(600);
                delay
            }
        };
        eprintln!(
            "Perplexity history {} saved={} discovered={} failed={}",
            progress.state, progress.saved, progress.discovered, progress.failed
        );
        drop(progress);
        tokio::select! {
            _ = capture.refresh.notified() => (),
            _ = tokio::time::sleep(Duration::from_secs(delay)) => (),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chat_hub_store::store::Store;

    #[test]
    fn invalid_targets_and_mismatched_captures_are_rejected() {
        for s in [
            "",
            ".",
            "..",
            "a..b",
            "a/b",
            "a%2fb",
            "a?b",
            "a#b",
            "https://example.test",
        ] {
            assert!(!valid_slug(s));
        }
        assert!(!Request {
            slug: None,
            options: None,
            text: None
        }
        .valid());
        let request = Request {
            slug: Some("thread-a".into()),
            options: None,
            text: Some("question".into()),
        };
        for result in [
            json!({"slug":"thread-b","turns":[["question","answer"]]}),
            json!({"slug":"thread-a","turns":[["other","answer"]]}),
            json!({"slug":"thread-a","turns":[["question",""]]}),
        ] {
            assert!(normalize(&request, &result).is_none());
        }
    }

    #[test]
    fn new_chat_choices_are_scoped_and_filtered() {
        let menu = public_options(&json!({"state":"ready","models":["Model 1.0", "bad\nname"],
            "modes":["research", "unknown"], "files":true, "selected":"missing","private":"hidden"}));
        assert_eq!(
            menu,
            json!({"state":"ready","models":["Model 1.0"],"modes":["research"],"selected":null,"files":true})
        );
        let mut req: Request = serde_json::from_value(json!({"text":"test","options":{
            "mode":"search","model":"Best","files":[{"name":"doc.txt","data":"YWJj"}]}}))
        .unwrap();
        assert!(req.valid());
        req.slug = Some("thread".into());
        assert!(!req.valid());
        req.slug = None;
        req.options.as_mut().unwrap().mode = "research".into();
        assert!(!req.valid());
        req.options.as_mut().unwrap().model.clear();
        assert!(req.valid());
        req.options.as_mut().unwrap().files[0].name = "../path".into();
        assert!(!req.valid());
    }

    #[test]
    fn progress_only_exposes_known_stages_and_the_current_answer() {
        let waiting =
            json!({"state":"waiting","stage":"searching","query":"private","url":"private"});
        assert_eq!(
            public_progress(&waiting),
            Some(json!({"state":"waiting","stage":"searching"}))
        );
        assert_eq!(
            public_progress(&json!({"state":"waiting","stage":"unknown"})).unwrap()["stage"],
            "accepted"
        );
        let reply = json!({"state":"streaming","answer":"partial","stage":"confirming","turns":["private"]});
        assert_eq!(
            public_progress(&reply),
            Some(json!({"state":"streaming","answer":"partial","stage":"confirming"}))
        );
        assert!(public_progress(&json!({"state":"streaming","answer":42})).is_none());
    }

    #[test]
    fn unanswered_history_keeps_the_question_but_cannot_complete_a_live_prompt() {
        let mut request = Request {
            slug: Some("example".into()),
            options: None,
            text: None,
        };
        let mut data = json!({"slug":"example","turns":[["question",null]]});
        let observation = normalize(&request, &data).unwrap();
        assert_eq!(observation.graph.len(), 1);
        assert_eq!(observation.current_node.as_deref(), Some("0-user"));
        assert_eq!(observation.completeness, "unanswered");
        let mut store = Store::in_memory().unwrap();
        store.ingest_observation(&observation).unwrap();
        request.text = Some("question".into());
        assert!(normalize(&request, &data).is_none());
        data["turns"] = json!([["unanswered", null], ["question", "response"]]);
        let graph = normalize(&request, &data).unwrap().graph;
        assert_eq!(graph.len(), 3);
        assert_eq!(graph[1].parent_id.as_deref(), Some("0-user"));
    }

    #[test]
    fn sync_resumes_only_committed_revisions_for_the_same_provider_and_parser() {
        let mut store = Store::in_memory().unwrap();
        let request = Request {
            slug: Some("example".into()),
            options: None,
            text: None,
        };
        let data = json!({"slug":"example","title":"A real title","times":[123.0],"updated":124.0,
                          "turns":[["question","answer"]]});
        let mut observation = normalize(&request, &data).unwrap();
        assert_eq!(observation.title, "A real title");
        assert_eq!(observation.graph[0].create_time, Some(json!(123.0)));
        observation.source_time = Some("revision".into());
        store.ingest_observation(&observation).unwrap();
        let versions = |parser| {
            store
                .cached_revisions("perplexity", "perplexity-web", parser)
                .unwrap()
        };
        assert_eq!(versions(PARSER)["example"], "revision");
        assert!(versions("other").is_empty());
        assert!(store
            .cached_revisions("perplexity", "other", PARSER)
            .unwrap()
            .is_empty());
    }

    #[test]
    fn followup_appears_in_same_searchable_chat() {
        let mut store = Store::in_memory().unwrap();
        let request = Request {
            slug: Some("thread-a".into()),
            options: None,
            text: None,
        };
        let mut result = json!({"slug":"thread-a","turns":[["question","answer"]]});
        let first = normalize(&request, &result).unwrap();
        let id = store.ingest_observation(&first).unwrap();
        result["turns"]
            .as_array_mut()
            .unwrap()
            .push(json!(["follow up", "syntheticneedle"]));
        let mut second = normalize(&request, &result).unwrap();
        second.observed_ms = first.observed_ms + 1;
        assert_eq!(store.ingest_observation(&second).unwrap(), id);
        assert_eq!(store.ingest_observation(&second).unwrap(), id);
        let page = store.chat_list_page_snapshot(20, None, None).unwrap();
        assert_eq!(page.items.len(), 1);
        assert_eq!(page.items[0]["provider"], "perplexity");
        let detail = store.detail_snapshot(&id).unwrap().conversation.unwrap();
        assert_eq!(detail["messages"].as_array().unwrap().len(), 4);
        assert_eq!(
            store
                .chat_search_page_snapshot("syntheticneedle", 20, None, None)
                .unwrap()
                .hits
                .len(),
            1
        );
    }
}
