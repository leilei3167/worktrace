use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

use axum::{Json, Router, extract::State, http::StatusCode, routing::post};
use serde_json::{Value, json};
use tokio::net::TcpListener;

use super::*;
use crate::storage;

struct TestCopy(PathBuf);

impl Drop for TestCopy {
    fn drop(&mut self) {
        for file in [
            "config.json",
            ".worktrace-native-copy",
            "worktrace.db",
            "worktrace.db-wal",
            "worktrace.db-shm",
        ] {
            let _ = fs::remove_file(self.0.join(file));
        }
        let _ = fs::remove_dir(&self.0);
    }
}

#[tokio::test]
async fn one_worker_retries_a_failure_without_waiting_for_the_production_interval() {
    let path = std::env::temp_dir().join(format!("worktrace-auto-retry-{}", std::process::id()));
    fs::create_dir(&path).unwrap();
    let copy = TestCopy(path);
    let data = copy.0.canonicalize().unwrap();
    storage::initialize_copy(&data).unwrap();
    let db = ReadDb::in_directory(&data).unwrap();
    let lease = Arc::new(db.acquire_write_lease().unwrap());
    let now = DateTime::parse_from_rfc3339("2026-12-18T20:00:00+08:00").unwrap();
    let day = now.date_naive();
    lease
        .connect()
        .unwrap()
        .execute(
            "INSERT INTO work_cards (date, title, created_at) VALUES (?1, 'Fixture work', ?2)",
            params![day.to_string(), now.to_rfc3339()],
        )
        .unwrap();

    let listener = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0))
        .await
        .unwrap();
    let address = listener.local_addr().unwrap();
    fs::write(data.join("config.json"), json!({"llm": {
        "enabled": true, "base_url": format!("http://{address}/v1"), "auto_daily_report_time": "20:00",
    }}).to_string()).unwrap();
    let calls = Arc::new(AtomicUsize::new(0));
    async fn fake(State(calls): State<Arc<AtomicUsize>>) -> (StatusCode, Json<Value>) {
        if calls.fetch_add(1, Ordering::SeqCst) == 0 {
            return (
                StatusCode::SERVICE_UNAVAILABLE,
                Json(json!({"error":"synthetic failure"})),
            );
        }
        (
            StatusCode::OK,
            Json(json!({"choices":[{"message":{"content":"# Fixture report"}}]})),
        )
    }
    let app = Router::new()
        .route("/v1/chat/completions", post(fake))
        .with_state(calls.clone());
    let server = tokio::spawn(async move { axum::serve(listener, app).await });
    let (stop, rx) = watch::channel(false);
    let task = tokio::spawn(run(
        db.clone(),
        lease,
        rx,
        Arc::new(move || now),
        Duration::from_millis(25),
        RemoteModelAccess(false),
    ));
    let outcome = tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            if completed_today(&db.connect().unwrap(), day).unwrap() {
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await;
    stop.send_replace(true);
    task.await.unwrap();
    server.abort();
    let _ = server.await;
    outcome.expect("second scheduled attempt succeeds");
    assert_eq!(calls.load(Ordering::SeqCst), 2);
}
