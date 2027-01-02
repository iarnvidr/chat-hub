//! Interactive login only. The regular reader and chat streams never use RFB.
use crate::{origin_matches, WebAuth, WebState};
use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        State,
    },
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
};
use std::time::Duration;
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
    time::{interval, timeout},
};

pub(crate) fn enabled(state: &WebState) -> bool {
    matches!(&state.auth, WebAuth::Authelia { .. })
        && state.live.as_ref().is_some_and(|l| l.chatgpt.is_some())
        && std::env::var("CHAT_HUB_INTERACTIVE_SIGNIN").as_deref() == Ok("1")
}

// The outer Authelia middleware verifies the actual peer and owner. Unlike a
// normal GET, a WebSocket handshake must always carry the exact HTTPS Origin.
fn allowed(auth: &WebAuth, headers: &HeaderMap) -> bool {
    matches!(auth, WebAuth::Authelia { origin, .. } if origin_matches(headers, origin, true))
        && headers
            .get("sec-fetch-site")
            .is_none_or(|value| value == "same-origin")
}

pub async fn window(
    State(state): State<WebState>,
    headers: HeaderMap,
    ws: WebSocketUpgrade,
) -> Response {
    if !enabled(&state) || !allowed(&state.auth, &headers) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let Some(live) = state.live else {
        return StatusCode::NOT_FOUND.into_response();
    };
    ws.protocols(["binary"])
        .max_frame_size(65536)
        .max_message_size(65536)
        .on_upgrade(move |mut ws| async move {
            let Ok(Ok(stream)) = timeout(Duration::from_secs(30), live.open_signin()).await else {
                let _ = ws.close().await;
                return;
            };
            let _ = timeout(Duration::from_secs(600), relay(&mut ws, stream)).await;
            let _ = ws.close().await;
        })
}

async fn relay(ws: &mut WebSocket, mut stream: TcpStream) {
    let mut buffer = [0; 32768];
    let mut heartbeat = interval(Duration::from_secs(20));
    heartbeat.tick().await;
    let mut awaiting_pong = false;
    loop {
        tokio::select! {
            result = stream.read(&mut buffer) => {
                let Ok(n) = result else { break };
                if n == 0 || ws.send(Message::Binary(buffer[..n].to_vec())).await.is_err() {
                    break;
                }
            }
            msg = ws.recv() => match msg {
                Some(Ok(Message::Binary(data))) => {
                    if stream.write_all(&data).await.is_err() {
                        break;
                    }
                }
                Some(Ok(Message::Pong(_))) => awaiting_pong = false,
                Some(Ok(Message::Ping(_))) => (),
                _ => break,
            },
            _ = heartbeat.tick() => {
                if awaiting_pong || ws.send(Message::Ping(Vec::new())).await.is_err() {
                    break;
                }
                awaiting_pong = true;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::http::HeaderValue;

    #[test]
    fn login_upgrade_requires_exact_origin_even_for_get() {
        let auth = WebAuth::Authelia {
            origin: "https://hub.example".parse().unwrap(),
            expected_user: "owner".into(),
            proxy_ips: Default::default(),
        };
        let mut h = HeaderMap::new();
        h.insert("host", HeaderValue::from_static("hub.example"));
        assert!(!allowed(&auth, &h));
        h.insert("origin", HeaderValue::from_static("https://hub.example"));
        assert!(allowed(&auth, &h));
        h.insert("sec-fetch-site", HeaderValue::from_static("cross-site"));
        assert!(!allowed(&auth, &h));
        h.remove("sec-fetch-site");
        h.append("origin", HeaderValue::from_static("https://other.example"));
        assert!(!allowed(&auth, &h));
        assert!(!allowed(&WebAuth::Token("token".into()), &h));
    }
}
