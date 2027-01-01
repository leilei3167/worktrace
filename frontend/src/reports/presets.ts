import type { ReportType } from './types'

export interface PromptPreset {
  key: string
  label: string
  /** 预设属于哪类提示词；空表示跟随当前标签。 */
  tab?: ReportType
  text: string
}

export const PROMPT_PRESETS: PromptPreset[] = [
  {
    key: 'standard',
    label: '标准研发日报',
    tab: 'daily',
    text: [
      '请按以下结构生成标准研发日报：',
      '1. 今日核心进展（按项目/模块分组，突出代码提交、问题定位与关键产出）',
      '2. 沟通与协作（飞书/会议/邮件中的关键结论与待办）',
      '3. 阻塞与风险',
      '4. 明日工作计划',
      '要求：客观精炼、避免流水账，使用 Markdown 列表输出。',
    ].join('\n'),
  },
  {
    key: 'outcome',
    label: '成果导向周报',
    tab: 'weekly',
    text: [
      '请以成果为导向生成本周工作周报：',
      '1. 本周核心交付与量化成果（突出上线/完成的功能、解决的关键问题）',
      '2. 重点项目推进与跨团队协同',
      '3. 技术沉淀与效率改进',
      '4. 下周重点目标与排期',
      '要求：面向团队管理者阅读，语言专业、条理清晰。',
    ].join('\n'),
  },
  {
    key: 'minimal',
    label: '极简三点式',
    text: [
      '请用极简三点式总结工作内容：',
      '- **已完成**：不超过 3 条核心产出',
      '- **进行中**：当前推进事项与进度',
      '- **下一步**：接下来最优先的 1-2 件事',
      '要求：每条一句话，总字数控制在 250 字以内。',
    ].join('\n'),
  },
]
