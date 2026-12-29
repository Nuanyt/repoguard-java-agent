// Agent 执行摘要数据整理（纯函数）：从扫描时间线提取四阶段摘要，无 DOM 依赖。

export function summarizeAgentFlow(payload) {
  const timeline = Array.isArray(payload && payload.timeline) ? payload.timeline : [];
  const summary = [...timeline]
    .reverse()
    .find((entry) => entry && entry.step === "agent_summary" && Array.isArray(entry.phases) && entry.phases.length);
  if (!summary) return null;
  return {
    status: String(summary.status || ""),
    phases: summary.phases.map((phase) => ({
      id: String(phase.id || ""),
      label: String(phase.label || phase.id || "-"),
      role: String(phase.role || ""),
      status: String(phase.status || ""),
      detail: String(phase.detail || ""),
    })),
    degradePath: String(summary.degrade_path || ""),
    evidence: summary.evidence && typeof summary.evidence === "object" ? summary.evidence : {},
  };
}
