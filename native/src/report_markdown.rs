use std::path::Path;

use serde_json::Value;

use crate::dashboard::{MessageOrder, format_duration, preview};

pub fn render(
    summary: &Value,
    message_order: &MessageOrder,
    weekly: bool,
    detailed: bool,
) -> String {
    let first = text(summary, "start_date");
    let last = text(summary, "end_date");
    let header = if weekly {
        format!("# 周报 ({first} ~ {last})")
    } else {
        format!("# 日报 ({first})")
    };
    let mut lines = vec![
        header,
        String::new(),
        format!(
            "- 活跃时长：**{}** | 离开/空闲：**{}**",
            nonempty(summary, "total_active_formatted", "0s"),
            nonempty(summary, "total_afk_formatted", "0s")
        ),
    ];
    let projects = rows(summary, "top_projects");
    if !projects.is_empty() {
        let projects = projects
            .iter()
            .take(5)
            .map(|p| format!("{} ({})", text(p, "project"), duration(p)))
            .collect::<Vec<_>>()
            .join("、");
        lines.push(format!("- 涉及项目：{projects}"));
    }

    lines.extend([String::new(), "## 核心产出 / 代码与研发".into()]);
    let commits = rows(summary, "git_commits");
    let files = rows(summary, "top_modified_files");
    for commit in commits.iter().take(if detailed { 15 } else { 8 }) {
        let hash = text(commit, "commit_hash")
            .chars()
            .take(7)
            .collect::<String>();
        let repo = text(commit, "repo");
        let repo = filename(repo).unwrap_or(repo);
        let branch = text(commit, "branch");
        let prefix = if branch.is_empty() {
            repo.to_owned()
        } else {
            format!("{repo}/{branch}")
        };
        lines.push(format!("- `{hash}` [{prefix}] {}", text(commit, "message")));
    }
    if !files.is_empty() {
        let files = files
            .iter()
            .take(if detailed { 10 } else { 5 })
            .map(|f| {
                let path = text(f, "path");
                format!(
                    "`{}` ({}次)",
                    filename(path).unwrap_or(path),
                    f["event_count"]
                )
            })
            .collect::<Vec<_>>()
            .join(", ");
        lines.push(format!("- 高频改动文件：{files}"));
    }
    if commits.is_empty() && files.is_empty() {
        lines.push("- 暂无 Git 提交或文件变更记录".into());
    }

    lines.extend([String::new(), "## AI 协作任务".into()]);
    let ai = rows(summary, "ai_sessions");
    for sess in ai.iter().take(if detailed { 12 } else { 6 }) {
        let tool = nonempty(sess, "tool", "ai");
        let title = nonempty(sess, "title", "(未命名会话)");
        let workspace = filename(text(sess, "workspace_path"))
            .map(|name| format!(" `{name}`"))
            .unwrap_or_default();
        lines.push(format!(
            "- **[{tool}]** {title}{workspace}（{} 轮）",
            sess["turn_count"]
        ));
        if let Some(prompt) = rows(sess, "user_prompts_preview")
            .first()
            .and_then(Value::as_str)
        {
            lines.push(format!("  - 需求/提问：{}", preview(prompt, 140)));
        }
        let reply = text(sess, "assistant_reply_preview");
        if detailed && !reply.is_empty() {
            lines.push(format!("  - 结果摘要：{}", preview(reply, 160)));
        }
    }
    if ai.is_empty() {
        lines.push("- 暂无 AI 协作会话记录".into());
    }

    lines.extend([String::new(), "## 飞书沟通与邮件".into()]);
    render_messages(&mut lines, summary, message_order, detailed);
    lines.extend([String::new(), "## 应用与时间分布".into()]);
    render_apps(&mut lines, summary, detailed);
    lines.extend([String::new(), "## 工作事件卡片".into()]);
    render_cards(&mut lines, summary);
    format!("{}\n", lines.join("\n").trim())
}

fn rows<'a>(data: &'a Value, key: &str) -> &'a [Value] {
    data[key].as_array().map(Vec::as_slice).unwrap_or_default()
}

fn text<'a>(data: &'a Value, key: &str) -> &'a str {
    data[key].as_str().unwrap_or_default()
}

fn nonempty<'a>(data: &'a Value, key: &str, fallback: &'a str) -> &'a str {
    let value = text(data, key);
    if value.is_empty() { fallback } else { value }
}

fn filename(path: &str) -> Option<&str> {
    Path::new(path).file_name().and_then(|name| name.to_str())
}

fn duration(item: &Value) -> String {
    format_duration(item["duration_sec"].as_f64().unwrap_or_default())
}

fn render_messages(lines: &mut Vec<String>, summary: &Value, order: &MessageOrder, detailed: bool) {
    for (platform, categories) in order {
        let data = &summary["im_activities"]["by_platform"][platform];
        let by_category = &data["by_category"];
        let breakdown = categories
            .iter()
            .map(|cat| format!("{cat}:{}", by_category[cat]["count"]))
            .collect::<Vec<_>>()
            .join("、");
        lines.push(format!(
            "- **{platform}**（共 {} 条：{breakdown}）",
            data["total"]
        ));
        for category in categories {
            for row in rows(&by_category[category], "items")
                .iter()
                .take(if detailed { 5 } else { 3 })
            {
                lines.push(format!(
                    "  - [{category}] {}: {}",
                    nonempty(row, "peer_or_channel", category),
                    text(row, "summary_text")
                ));
            }
        }
    }
    if order.is_empty() {
        lines.push("- 暂无 IM 或邮件记录".into());
    }
}

fn render_apps(lines: &mut Vec<String>, summary: &Value, detailed: bool) {
    let apps = rows(summary, "top_apps");
    for app in apps.iter().take(if detailed { 10 } else { 6 }) {
        lines.push(format!(
            "- {}：{}（{}%）",
            text(app, "app_name"),
            duration(app),
            app["pct"]
        ));
    }
    if apps.is_empty() {
        lines.push("- 暂无应用使用记录".into());
    }
    let domains = rows(summary, "top_domains");
    if !domains.is_empty() {
        let domains = domains
            .iter()
            .take(if detailed { 8 } else { 5 })
            .map(|d| format!("{} ({})", text(d, "domain"), duration(d)))
            .collect::<Vec<_>>()
            .join("、");
        lines.push(format!("- 常访问域名：{domains}"));
    }
}

fn render_cards(lines: &mut Vec<String>, summary: &Value) {
    let cards = rows(summary, "work_cards");
    for card in cards {
        let time = nonempty(card, "time_point", "--:--");
        let time = if time == "--:--" {
            String::new()
        } else {
            format!("[{time}] ")
        };
        let manual = if card["is_manual"].as_bool() == Some(true) {
            "[手动记录] "
        } else {
            ""
        };
        let project = text(card, "project");
        let project = if project.is_empty() {
            String::new()
        } else {
            format!("（{project}）")
        };
        lines.push(format!(
            "- {time}{manual}**{}**{project}：{}",
            card["title"].as_str().unwrap_or("未命名"),
            text(card, "summary")
        ));
        for output in rows(card, "key_outputs").iter().take(4) {
            lines.push(format!(
                "  - {}",
                output
                    .as_str()
                    .map(str::to_owned)
                    .unwrap_or_else(|| output.to_string())
            ));
        }
    }
    if cards.is_empty() {
        lines.push("- 暂无工作事件卡片".into());
    }
}
