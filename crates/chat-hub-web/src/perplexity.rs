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
use serde::Deserialize;
use serde_json::{json, Value};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::sync::Mutex;

pub struct Capture {
    writer: ObservationWriter,
    job: Mutex<Option<Job>>,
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
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    slug: Option<String>,
    text: Option<String>,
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
    Ok(Json(json!({"state":name})))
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
            status: json!({"state":"waiting"}),
        });
    }
    let response = json!({"job_id":id});
    tokio::spawn(async move {
        let capture = live.perplexity.as_ref().unwrap();
        let outcome = tokio::time::timeout(
            Duration::from_secs(210),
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

async fn collect(live: &Live, capture: &Capture, id: &str, request: Request) -> Option<Value> {
    let path = format!("/perplexity/{id}");
    let payload = json!({"slug":request.slug,"text":request.text});
    let (202, _) = live
        .request("POST", &path, payload.to_string().as_bytes())
        .await
        .ok()?
    else {
        return None;
    };
    loop {
        tokio::time::sleep(Duration::from_millis(750)).await;
        let (200, body) = live.request("GET", &path, b"").await.ok()? else {
            return None;
        };
        let result: Value = serde_json::from_slice(&body).ok()?;
        match result["state"].as_str()? {
            "waiting" => (),
            "streaming" => {
                let answer = result["answer"].as_str()?;
                if answer.len() > 2_000_000 {
                    return None;
                }
                capture.job.lock().await.as_mut()?.status =
                    json!({"state":"streaming","answer":answer});
            }
            "needs_sign_in" => return Some(json!({"state":"needs_sign_in"})),
            "done" => {
                let observation = normalize(&request, &result)?;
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
    for (i, turn) in turns.iter().enumerate() {
        if turn.as_array()?.len() != 2 {
            return None;
        }
        for (index, role) in ["user", "assistant"].iter().enumerate() {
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
                create_time: None,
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
        title: turns[0][0].as_str()?.chars().take(120).collect(),
        current_node: parent,
        graph,
        raw_payload: json!({"slug":slug,"turns":turns}),
        source_time: None,
        observed_ms: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .ok()?
            .as_millis() as i64,
        parser: "perplexity-web-v1".into(),
        completeness: "rendered".into(),
    })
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
            text: None
        }
        .valid());
        let request = Request {
            slug: Some("thread-a".into()),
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
    fn followup_appears_in_same_searchable_chat() {
        let mut store = Store::in_memory().unwrap();
        let request = Request {
            slug: Some("thread-a".into()),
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
