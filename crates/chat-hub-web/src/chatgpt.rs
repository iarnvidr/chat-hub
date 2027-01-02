//! Browser discovery supplies IDs and revision times only. The existing
//! capture proxy owns the transcripts, account attribution and durable writes.
use crate::{
    check_bridge_access, has_read_access,
    live::{valid_conversation_id, Live},
    WebState,
};
use axum::{
    body::Bytes,
    extract::State,
    http::{HeaderMap, StatusCode},
    Json,
};
use chat_hub_store::store::Store;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::HashSet, sync::Arc, time::Duration};
use tokio::{
    sync::{Mutex, Notify},
    time::sleep,
};

#[derive(Clone, Copy, Serialize)]
struct Progress {
    state: &'static str,
    discovered: usize,
    saved: usize,
    failed: usize,
}

impl Default for Progress {
    fn default() -> Self {
        Self {
            state: "listing",
            discovered: 0,
            saved: 0,
            failed: 0,
        }
    }
}

#[derive(Default)]
pub struct Library {
    progress: Mutex<Progress>,
    wake: Notify,
}

async fn report(state: WebState, refresh: bool) -> Result<Json<Value>, StatusCode> {
    let lib = state
        .live
        .as_ref()
        .and_then(|l| l.chatgpt.as_ref())
        .ok_or(StatusCode::NOT_FOUND)?;
    let mut p = lib.progress.lock().await;
    if refresh && !matches!(p.state, "listing" | "syncing") {
        *p = Progress::default();
        lib.wake.notify_one();
    }
    Ok(Json(json!(*p)))
}

pub async fn session(
    State(state): State<WebState>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, StatusCode> {
    check_bridge_access(&state, &headers)?;
    let live = state.live.ok_or(StatusCode::NOT_FOUND)?;
    let lib = live.chatgpt.as_ref().ok_or(StatusCode::NOT_FOUND)?;
    if body.len() > 1024 {
        return Err(StatusCode::PAYLOAD_TOO_LARGE);
    }
    let payload: Value = serde_json::from_slice(&body).map_err(|_| StatusCode::BAD_REQUEST)?;
    if !matches!(payload["action"].as_str(), Some("email" | "check" | "code")) {
        return Err(StatusCode::BAD_REQUEST);
    }
    let (200, reply) = live
        .request("POST", "/chatgpt/session", &body)
        .await
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?
    else {
        return Err(StatusCode::SERVICE_UNAVAILABLE);
    };
    let result: Value = serde_json::from_slice(&reply).map_err(|_| StatusCode::BAD_GATEWAY)?;
    let allowed = [
        "connected",
        "needs_sign_in",
        "code",
        "approval",
        "federated",
        "password",
        "challenge",
        "unconfirmed",
        "email_failed",
        "expired",
        "retry_code",
        "invalid",
        "busy",
        "cooldown",
    ];
    let name = result["state"]
        .as_str()
        .filter(|s| allowed.contains(s))
        .unwrap_or("unavailable");
    if name == "connected" {
        let mut progress = lib.progress.lock().await;
        if matches!(progress.state, "needs_sign_in" | "unavailable") {
            *progress = Progress::default();
            lib.wake.notify_one();
        }
    }
    Ok(Json(json!({"state":name})))
}

pub async fn status(
    State(state): State<WebState>,
    headers: HeaderMap,
) -> Result<Json<Value>, StatusCode> {
    if !has_read_access(&state, &headers) {
        return Err(StatusCode::UNAUTHORIZED);
    }
    report(state, false).await
}

pub async fn refresh(
    State(state): State<WebState>,
    headers: HeaderMap,
) -> Result<Json<Value>, StatusCode> {
    check_bridge_access(&state, &headers)?;
    report(state, true).await
}

#[derive(Deserialize)]
struct Item {
    id: String,
    updated: Option<f64>,
}

async fn command(live: &Live, payload: Value) -> Result<Value, &'static str> {
    let (200, body) = live
        .request("POST", "/chatgpt/history", payload.to_string().as_bytes())
        .await
        .map_err(|_| "unavailable")?
    else {
        return Err("unavailable");
    };
    let data: Value = serde_json::from_slice(&body).map_err(|_| "unavailable")?;
    match data["state"].as_str() {
        Some("needs_sign_in") => Err("needs_sign_in"),
        Some("rate_limited") => Err("rate_limited"),
        Some("ready" | "listing" | "visited") => Ok(data),
        _ => Err("unavailable"),
    }
}

fn current(revision: Option<f64>, item: &Item) -> bool {
    match (revision, item.updated) {
        (Some(have), Some(want)) => want > 0.0 && have + 0.001 >= want,
        // Sidebar-only links have no revision. Preserve a matching cache
        // until a newer provider timestamp is actually observed.
        (Some(have), None) => have > 0.0,
        _ => false,
    }
}

async fn visit(live: &Live, store: &mut Store, item: &Item) -> Result<bool, &'static str> {
    if !valid_conversation_id(&item.id) {
        return Ok(false);
    }
    let cached = store
        .cached_chatgpt_time(&item.id)
        .map_err(|_| "unavailable")?;
    if current(cached, item) {
        return Ok(true);
    }
    let previous = store
        .chatgpt_snapshot(&item.id)
        .map_err(|_| "unavailable")?;
    let result = command(live, json!({"visit":item.id})).await?;
    if result["state"] != "visited" {
        return Ok(false);
    }
    for _ in 0..24 {
        sleep(Duration::from_millis(250)).await;
        if let Some((id, time)) = store
            .chatgpt_snapshot(&item.id)
            .map_err(|_| "unavailable")?
        {
            if current(time, item)
                || item.updated.is_none()
                || (time.is_none() && previous.map(|p| p.0) != Some(id))
            {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

async fn sweep(live: &Live, store: &mut Store, lib: &Library) -> Result<(), &'static str> {
    *lib.progress.lock().await = Progress::default();
    let mut page = command(live, json!({"scan":true})).await?;
    while page["state"] == "listing" {
        lib.progress.lock().await.discovered =
            page["discovered"].as_u64().unwrap_or_default() as usize;
        sleep(Duration::from_secs(2)).await;
        page = command(live, json!({"offset":0})).await?;
    }
    let mut items = Vec::new();
    let mut seen = HashSet::new();
    let complete = page["complete"] == true;
    loop {
        if page["state"] != "ready" {
            return Err("incomplete");
        }
        let batch: Vec<Item> =
            serde_json::from_value(page["items"].take()).map_err(|_| "incomplete")?;
        if batch.is_empty() && page["more"] == true {
            return Err("incomplete");
        }
        for item in batch {
            if !valid_conversation_id(&item.id) || !seen.insert(item.id.clone()) {
                return Err("incomplete");
            }
            items.push(item);
        }
        if page["more"] != true {
            break;
        }
        page = command(live, json!({"offset":items.len()})).await?;
    }
    *lib.progress.lock().await = Progress {
        state: "syncing",
        discovered: items.len(),
        saved: 0,
        failed: 0,
    };
    let mut consecutive = 0;
    for item in &items {
        match visit(live, store, item).await {
            Ok(true) => {
                lib.progress.lock().await.saved += 1;
                consecutive = 0;
            }
            Err(reason @ ("needs_sign_in" | "rate_limited")) => return Err(reason),
            _ => {
                lib.progress.lock().await.failed += 1;
                consecutive += 1;
                if consecutive >= 5 {
                    return Err("incomplete");
                }
            }
        }
    }
    if complete && lib.progress.lock().await.failed == 0 {
        Ok(())
    } else {
        Err("incomplete")
    }
}

pub async fn sync(live: Arc<Live>, mut store: Store) {
    let Some(lib) = live.chatgpt.as_ref() else {
        return;
    };
    let mut retry = 15;
    loop {
        let outcome = sweep(&live, &mut store, lib).await;
        let delay = match outcome {
            Ok(()) => {
                retry = 15;
                1800
            }
            Err("rate_limited") => 1800,
            Err("needs_sign_in") => 300,
            Err("incomplete") => 600,
            Err(_) => {
                let seconds = retry;
                retry = (retry * 2).min(600);
                seconds
            }
        };
        {
            let mut p = lib.progress.lock().await;
            p.state = outcome.err().unwrap_or("complete");
            eprintln!(
                "ChatGPT history {} saved={} discovered={} failed={}",
                p.state, p.saved, p.discovered, p.failed
            );
        }
        tokio::select! { _=sleep(Duration::from_secs(delay))=>{}, _=lib.wake.notified()=>{} }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reuse_matching_chats_and_only_visit_missing_or_newer_revisions() {
        let item = Item {
            id: "test".into(),
            updated: Some(21.3),
        };
        assert!(current(Some(21.3), &item));
        assert!(!current(None, &item));
        assert!(!current(Some(21.0), &item));
        assert!(current(
            Some(21.3),
            &Item {
                id: "test".into(),
                updated: None
            }
        ));
    }
}
