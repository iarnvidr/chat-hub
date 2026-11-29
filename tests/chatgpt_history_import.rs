use chat_hub::{capture, importer, store::Store};
use serde_json::{json, Value};

mod common;

fn graph() -> Value {
    serde_json::from_slice::<Value>(include_bytes!("fixtures/chatgpt-export/array.json")).unwrap()
        [0]
    .clone()
}

fn envelope(scope: &str, doc: &Value) -> Vec<u8> {
    serde_json::to_vec(
        &json!({"format":"chat-hub-history-v1", "account_scope":scope, "conversations":[doc]}),
    )
    .unwrap()
}

#[test]
fn fallback_oauth_graph_import_reports_imported_then_unchanged() {
    let mut store = Store::in_memory().unwrap();
    let scope = format!("chatgpt:oauth:{}", "a".repeat(64));
    let bytes = envelope(&scope, &graph());

    let first = importer::import_chatgpt_history(&mut store, &bytes).unwrap();
    assert_eq!(
        first,
        importer::ImportReceipt {
            imported: 1,
            ..Default::default()
        }
    );
    let revision = store.library_revision().unwrap();

    let replay = importer::import_chatgpt_history(&mut store, &bytes).unwrap();
    assert_eq!(
        replay,
        importer::ImportReceipt {
            unchanged: 1,
            ..Default::default()
        }
    );
    assert_eq!(store.library_revision().unwrap(), revision);
    let rows = store.library_snapshot().unwrap().conversations;
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0]["account_scope"], scope);
}

fn assert_oauth_metadata_rejected_before_graph_import(field: &str, value: Value) {
    let dir = common::temp_dir("chatgpt-history-oauth-metadata");
    let path = dir.join("library.sqlite");
    let mut store = Store::open(path.to_str().unwrap()).unwrap();
    let inspector =
        rusqlite::Connection::open_with_flags(&path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)
            .unwrap();
    let row_counts = || -> (i64, i64, i64, i64) {
        inspector
            .query_row(
                "SELECT (SELECT count(*) FROM conversations),
                        (SELECT count(*) FROM observations),
                        (SELECT count(*) FROM projects),
                        (SELECT count(*) FROM conversation_projects)",
                [],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
            )
            .unwrap()
    };
    let scope = format!("chatgpt:oauth:{}", "a".repeat(64));
    let mut body: Value = serde_json::from_slice(&envelope(&scope, &graph())).unwrap();
    body[field] = value;

    let before_revision = store.library_revision().unwrap();
    let before_counts = row_counts();
    let result = importer::import_chatgpt_history(&mut store, &serde_json::to_vec(&body).unwrap());
    let after_revision = store.library_revision().unwrap();
    let after_counts = row_counts();
    drop(inspector);
    drop(store);
    std::fs::remove_dir_all(dir).unwrap();

    assert_eq!(result.unwrap_err().code, "invalid_request");
    assert_eq!(
        after_counts, before_counts,
        "conversation, observation, project, and membership rows"
    );
    assert_eq!(after_revision, before_revision);
}

#[test]
fn fallback_oauth_title_catalog_is_rejected_before_graph_import() {
    assert_oauth_metadata_rejected_before_graph_import(
        "project_catalog",
        json!([{"id":"project-1","title":"Project one"}]),
    );
}

#[test]
fn fallback_oauth_null_membership_is_rejected_before_graph_import() {
    assert_oauth_metadata_rejected_before_graph_import(
        "conversation_projects",
        json!([{"conversation_id":"unrelated","project_id":null}]),
    );
}

#[test]
fn fetched_graph_and_live_snapshot_share_account_identity_without_losing_branches() {
    let mut store = Store::in_memory().unwrap();
    let scope = format!("chatgpt:observed:{}", "a".repeat(64));
    let doc = graph();
    let bytes = envelope(&scope, &doc);
    assert_eq!(
        importer::import_chatgpt_history(&mut store, &bytes)
            .unwrap()
            .imported,
        1
    );
    assert_eq!(
        importer::import_chatgpt_history(&mut store, &bytes)
            .unwrap()
            .unchanged,
        1
    );
    let mut later = doc.clone();
    later["title"] = json!("Updated by a live snapshot");
    later["update_time"] = json!(1900000000);
    let observation =
        capture::normalize_chatgpt_document_in_scope(&later, "live-test", 1900000000000, &scope)
            .unwrap();
    store.ingest_observation(&observation).unwrap();
    let rows = store.library_snapshot().unwrap().conversations;
    assert_eq!(
        rows.len(),
        1,
        "fetch and capture must reconcile into the same authoritative conversation"
    );
    assert_eq!(rows[0]["account_scope"], scope);
    assert_eq!(rows[0]["title"], "Updated by a live snapshot");
    let id = rows[0]["id"].as_str().unwrap();
    let detail = store.detail_snapshot(id).unwrap().conversation.unwrap();
    assert_eq!(
        detail["nodes"].as_array().unwrap().len(),
        doc["mapping"].as_object().unwrap().len()
    );
    assert!(detail["messages"]
        .as_array()
        .unwrap()
        .iter()
        .any(|m| m["node_id"] == "left"));
    assert!(detail["messages"]
        .as_array()
        .unwrap()
        .iter()
        .any(|m| m["node_id"] == "right"));
}

#[test]
fn failed_graph_does_not_discard_valid_chunk_or_block_other_project_mappings() {
    let mut store = Store::in_memory().unwrap();
    let scope = format!("chatgpt:observed:{}", "c".repeat(64));
    let mut good = graph();
    let good_id = "canonical-good-conversation";
    good["conversation_id"] = json!(good_id);
    let bad_id = "broken-conversation";
    let body = json!({
        "format":"chat-hub-history-v1",
        "account_scope":scope,
        "conversations":[
            good,
            {"id":"noncanonical-id","conversation_id":bad_id,"mapping":"malformed"}
        ],
        "project_catalog":[{"id":"project-1","title":"Project one"}],
        "conversation_projects":[
            {"conversation_id":good_id,"project_id":"project-1"},
            {"conversation_id":bad_id,"project_id":"project-1"}
        ]
    });

    let receipt =
        importer::import_chatgpt_history(&mut store, &serde_json::to_vec(&body).unwrap()).unwrap();
    assert_eq!(
        receipt,
        importer::ImportReceipt {
            imported: 1,
            failed: 1,
            errors: vec![importer::ItemError {
                item_index: 1,
                code: "invalid_item",
                message: "Conversation entry is invalid.",
            }],
            ..Default::default()
        }
    );
    let projects = store.projects_snapshot("chatgpt").unwrap();
    assert_eq!(projects.projects.len(), 1);
    assert_eq!(projects.projects[0]["conversation_count"], 1);
    assert!(store.contains_source("chatgpt", &scope, good_id).unwrap());
    assert!(!store.contains_source("chatgpt", &scope, bad_id).unwrap());
}

#[test]
fn graph_chunk_preflights_memberships_in_the_exact_observed_account() {
    let mut store = Store::in_memory().unwrap();
    let scope = format!("chatgpt:observed:{}", "a".repeat(64));
    let other_scope = format!("chatgpt:observed:{}", "b".repeat(64));
    let mut existing = graph();
    existing["id"] = json!("already-saved");
    importer::import_chatgpt_history(&mut store, &envelope(&other_scope, &existing)).unwrap();
    let mut body: Value = serde_json::from_slice(&envelope(&scope, &graph())).unwrap();
    body["project_catalog"] = json!([{"id":"project-1","title":"Project one"}]);
    body["conversation_projects"] =
        json!([{"conversation_id":"already-saved","project_id":"project-1"}]);
    let bytes = serde_json::to_vec(&body).unwrap();

    let before = store.library_revision().unwrap();
    let result = importer::import_chatgpt_history(&mut store, &bytes);
    assert_eq!(result.unwrap_err().code, "invalid_request");
    assert_eq!(store.library_revision().unwrap(), before);
    assert_eq!(store.library_snapshot().unwrap().conversations.len(), 1);
    assert!(store
        .projects_snapshot("chatgpt")
        .unwrap()
        .projects
        .is_empty());

    // The same membership is valid when its target already exists in this account.
    importer::import_chatgpt_history(&mut store, &envelope(&scope, &existing)).unwrap();
    let receipt = importer::import_chatgpt_history(&mut store, &bytes).unwrap();
    assert_eq!(receipt.imported, 1);
    let projects = store.projects_snapshot("chatgpt").unwrap();
    assert_eq!(projects.projects.len(), 1);
    assert_eq!(
        projects.projects[0]["project_key"],
        format!("project:{}", json!(["chatgpt", scope, "project-1"]))
    );
    assert_eq!(projects.projects[0]["conversation_count"], 1);
}

#[test]
fn direct_accounts_are_isolated_and_generic_files_cannot_select_their_scope() {
    let mut store = Store::in_memory().unwrap();
    let doc = graph();
    for letter in ["a", "b"] {
        let scope = format!("chatgpt:observed:{}", letter.repeat(64));
        assert_eq!(
            importer::import_chatgpt_history(&mut store, &envelope(&scope, &doc))
                .unwrap()
                .imported,
            1
        );
    }
    let claimed = format!("chatgpt:observed:{}", "a".repeat(64));
    assert_eq!(
        importer::import_chatgpt(&mut store, &envelope(&claimed, &doc))
            .unwrap()
            .imported,
        1
    );
    let rows = store.library_snapshot().unwrap().conversations;
    assert_eq!(rows.len(), 3);
    assert!(rows
        .iter()
        .any(|c| c["account_scope"] == "provisional:default"));
    for scope in [
        "",
        "provisional:default",
        "chatgpt:observed:short",
        "chatgpt:oauth:../../other",
    ] {
        assert!(importer::import_chatgpt_history(&mut store, &envelope(scope, &doc)).is_err());
    }
    assert_eq!(store.library_snapshot().unwrap().conversations.len(), 3);
}
