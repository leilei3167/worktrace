use chrono::{DateTime, FixedOffset, NaiveDate};
use rusqlite::{Connection, Result};
use serde_json::{Value, json};

use crate::{config::ReportTemplates, history::best_daily_reports, report_markdown, work_summary};

const PRIORITY: &str = "请严格遵循以下三级优先级生成报告：\n1. 【最高优先级】若用户在当前对话中提出了具体的格式、字数、语气、删减或内容要求，必须优先按用户本次要求输出；\n";
const CUSTOM_INSTRUCTIONS: &str = "2. 【次优先级】否则严格按照 `user_report_prompt` 原文规定的结构、标题、语气和风格生成，不要擅自替换成其他固定模板；\n3. 【事实底线】所有内容必须严格基于 `summary` 中的真实记录（优先体现 `work_cards`，尤其是标记 `is_manual: true` 的手动记录），严禁编造数据中不存在的项目、任务、会议或时间。";
const BASIC_INSTRUCTIONS: &str = "2. 【次优先级】当前未配置自定义模板（`user_report_prompt` 为空），请基于 `summary` 中的真实事实清晰、精炼地组织要点（优先体现 `work_cards` 与 `[手动记录]`，无数据的模块直接省略，不要机械照抄空模板小节）；\n3. 【事实底线】严禁编造未记录的提交、会议、任务结果或时间统计。";
const WEEKLY_REFERENCE: &str = "\n4. 【周报参考】本次返回包含 `saved_daily_reports`（本周已保存的每日日报，手动生成版本优先级更高），请优先结合这些已保存日报与 `work_cards` 汇总本周核心脉络与产出，并补充遗漏细节。";
const CUSTOM_GUIDELINES: &str = "优先级：(1) 用户当前对话指令 > (2) 严格遵循 user_report_prompt 模板与风格 > (3) 仅基于 summary 真实记录。已省略默认 markdown_draft，请勿套用固定五段式模板。";
const BASIC_GUIDELINES: &str = "优先级：(1) 用户当前对话指令 > (2) 无自定义模板时按实际主题精炼总结（省略空小节，勿照搬固定空模板）> (3) 仅基于 summary 真实记录。优先体现 work_cards 与 [手动记录]，时间统计保持与 summary 一致。";

pub struct ReportPeriod {
    pub weekly: bool,
    pub detailed: bool,
    pub first: NaiveDate,
    pub last: NaiveDate,
}

impl ReportPeriod {
    pub fn generate(
        self,
        conn: &Connection,
        templates: ReportTemplates,
        now: DateTime<FixedOffset>,
    ) -> Result<Value> {
        let snapshot = work_summary::snapshot(conn, self.first, self.last, self.detailed, now)?;
        let mut summary = snapshot.summary;
        let first = self.first.to_string();
        let last = self.last.to_string();
        let daily_prompt = templates.report_prompt.trim();
        let weekly_prompt = templates.weekly_report_prompt.trim();
        let custom = if self.weekly && !weekly_prompt.is_empty() {
            weekly_prompt
        } else {
            daily_prompt
        };
        let references: Vec<_> = if self.weekly {
            best_daily_reports(conn, &first, &last)?.into_iter().map(|reference| {
                let label = if reference.source == "manual" { "手动生成" } else { "AI 自动生成" };
                json!({"id": reference.id, "date": reference.date, "source": reference.source,
                       "source_label": label, "updated_at": reference.updated_at, "markdown": reference.markdown})
            }).collect()
        } else {
            Vec::new()
        };
        if !references.is_empty() {
            summary["saved_daily_reports"] = json!(&references);
        }
        let (source, draft, instructions, guidelines) = if custom.is_empty() {
            (
                "none",
                report_markdown::render(
                    &summary,
                    &snapshot.message_order,
                    self.weekly,
                    self.detailed,
                ),
                BASIC_INSTRUCTIONS,
                BASIC_GUIDELINES,
            )
        } else {
            (
                "user_custom_prompt",
                String::new(),
                CUSTOM_INSTRUCTIONS,
                CUSTOM_GUIDELINES,
            )
        };
        let reference_help = if references.is_empty() {
            ""
        } else {
            WEEKLY_REFERENCE
        };
        let mut result = json!({
            "report_type": if self.weekly { "weekly" } else { "daily" },
            "style": if self.detailed { "detailed" } else { "concise" },
            "start_date": first, "end_date": last, "template_source": source,
            "user_report_prompt": custom, "instructions_for_agent": format!("{PRIORITY}{instructions}{reference_help}"),
            "formatting_guidelines": guidelines, "summary": summary, "markdown_draft": draft,
        });
        if self.weekly {
            result["saved_daily_reports"] = json!(references);
        }
        Ok(result)
    }
}

pub fn dynamic_prompt(weekly: bool, day: NaiveDate, templates: ReportTemplates) -> String {
    // The legacy weekly prompt uses the daily template; its context tool uses the weekly override.
    let custom = templates.report_prompt.trim();
    let (kind, style, label, period, organization) = if weekly {
        (
            "weekly",
            "detailed",
            "周报",
            format!("包含 {day} 所在周的"),
            "条理清晰、重点突出地",
        )
    } else {
        (
            "daily",
            "concise",
            "日报",
            format!("我在 {day} 的"),
            "清晰、精炼地",
        )
    };
    let config_note = if custom.is_empty() { "" } else { "与配置" };
    let mut prompt = format!(
        "请调用 `generate_report_context(report_type='{kind}', date='{day}', style='{style}')` 获取{period}完整本地工作记录{config_note}，然后按以下优先级输出中文工作{label}：\n1. 【最高优先级】若我在本次对话中提出了具体格式、字数、语气或删减要求，必须优先按本次指令执行；\n"
    );
    if custom.is_empty() {
        prompt.push_str(&format!("2. 【次优先级】当前未预设固定模板，请按实际工作主题与项目{organization}整理要点（优先体现工作卡片与手动记录，无数据的部分直接省略）；\n3. 【事实底线】严禁编造任何未出现在记录中的工作内容。"));
    } else {
        prompt.push_str(&format!("2. 【次优先级】否则严格按照以下用户预设模板与风格生成：\n{custom}\n3. 【事实底线】所有内容严格基于真实记录（优先体现工作卡片与手动记录），严禁编造任何未出现在记录中的工作内容。"));
    }
    prompt
}
