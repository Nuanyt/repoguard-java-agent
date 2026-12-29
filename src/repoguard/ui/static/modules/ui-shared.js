// 纯展示标签模块：模型档位/适配摘要与 Agent 阶段状态文案（无 DOM 依赖，可独立单测）。

export function modelTierLabel(tier) {
  return ({
    free_api: "免费 API",
    paid_api: "付费 API",
    local: "本地模型",
    offline_stub: "离线 stub",
    unknown: "未知档位",
  })[String(tier || "unknown")] || "未知档位";
}

export function modelTierShort(tier) {
  return ({ free_api: "免费", paid_api: "付费", local: "本地", offline_stub: "离线" })[String(tier || "")] || "";
}

export function modelAdapterBrief(adapter) {
  const info = adapter && typeof adapter === "object" ? adapter : {};
  const parts = [];
  if (info.tier) parts.push(modelTierLabel(info.tier));
  if (info.adapter) parts.push(`适配 ${info.adapter}`);
  if (info.thinking_disabled) parts.push("已关闭思考");
  if (info.max_retries != null) parts.push(`重试 ${info.max_retries} 次`);
  if (info.concurrency_limit) parts.push(`并发 ${info.concurrency_limit}`);
  return parts.join(" · ");
}

export function flowStatusLabel(status) {
  const key = String(status || "").toLowerCase();
  if (key === "completed" || key === "ok" || key === "success") return "已完成";
  if (key === "degraded" || key === "partial" || key === "skipped") return "降级/跳过";
  if (key === "failed" || key === "error") return "失败";
  if (key === "running" || key === "started") return "进行中";
  return key || "-";
}
