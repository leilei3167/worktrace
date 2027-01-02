use serde_json::Value;

#[derive(Default)]
pub(super) struct Decoder {
    line: Vec<u8>,
    data: String,
    event_error: bool,
    saw_done: bool,
}

pub(super) enum ModelEvent {
    Text(String),
    Done,
}

impl Decoder {
    pub fn feed(&mut self, chunk: &[u8]) -> Result<Vec<ModelEvent>, &'static str> {
        let mut events = Vec::new();
        for line in chunk.split_inclusive(|byte| *byte == b'\n') {
            self.line.extend_from_slice(line);
            if self.line.last() != Some(&b'\n') {
                continue;
            }
            let text = std::str::from_utf8(&self.line)
                .map_err(|_| "Loopback model stream is not UTF-8")?;
            let text = text.trim_end_matches(['\r', '\n']);
            if text.is_empty() {
                let data = std::mem::take(&mut self.data);
                let event_error = std::mem::take(&mut self.event_error);
                if event_error {
                    return Err("Loopback model reported a stream error");
                }
                if data.trim() == "[DONE]" {
                    self.saw_done = true;
                    events.push(ModelEvent::Done);
                    self.line.clear();
                    break;
                }
                if !data.is_empty()
                    && let Some(text) = parse_delta(&data)?
                {
                    events.push(ModelEvent::Text(text));
                }
            } else if let Some(data) = text.strip_prefix("data:") {
                if !self.data.is_empty() {
                    self.data.push('\n');
                }
                self.data.push_str(data.strip_prefix(' ').unwrap_or(data));
            } else if let Some(event) = text.strip_prefix("event:") {
                self.event_error = event.trim() == "error";
            }
            self.line.clear();
        }
        Ok(events)
    }

    pub fn complete(&self) -> bool {
        self.saw_done
    }
}

fn parse_delta(data: &str) -> Result<Option<String>, &'static str> {
    let payload: Value = serde_json::from_str(data)
        .map_err(|_| "Loopback model returned an invalid stream event")?;
    if payload.get("error").is_some_and(|value| !value.is_null()) {
        return Err("Loopback model reported a stream error");
    }
    let choice = &payload["choices"][0];
    if choice["finish_reason"]
        .as_str()
        .is_some_and(|reason| reason != "stop")
    {
        return Err("Loopback model did not complete the report");
    }
    Ok(choice["delta"]["content"]
        .as_str()
        .or_else(|| choice["message"]["content"].as_str())
        .filter(|text| !text.is_empty())
        .map(str::to_owned))
}
