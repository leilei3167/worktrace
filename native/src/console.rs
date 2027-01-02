use axum::extract::Path;
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use rust_embed::RustEmbed;

#[derive(RustEmbed)]
#[folder = "../worktrace/web/static/ui/"]
struct Console;

pub async fn index() -> Response {
    let mut response = embedded("index.html");
    response
        .headers_mut()
        .insert(header::CACHE_CONTROL, "no-cache".parse().unwrap());
    response
}

pub async fn asset(Path(name): Path<String>) -> Response {
    embedded(&format!("assets/{name}"))
}

fn embedded(name: &str) -> Response {
    match Console::get(name) {
        Some(file) => {
            let content_type = mime_guess::from_path(name).first_or_octet_stream();
            ([(header::CONTENT_TYPE, content_type.as_ref())], file.data).into_response()
        }
        None => StatusCode::NOT_FOUND.into_response(),
    }
}
