// 轻量 ES 模块单元测试：node --test tests/e2e/modules.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import { summarizeAgentFlow } from "../../src/repoguard/ui/static/modules/agent-flow.js";
import {
  flowStatusLabel,
  modelAdapterBrief,
  modelTierLabel,
  modelTierShort,
} from "../../src/repoguard/ui/static/modules/ui-shared.js";

test("model tier labels and adapter brief are deterministic", () => {
  assert.equal(modelTierLabel("free_api"), "免费 API");
  assert.equal(modelTierLabel("paid_api"), "付费 API");
  assert.equal(modelTierLabel("local"), "本地模型");
  assert.equal(modelTierShort("free_api"), "免费");
  assert.equal(
    modelAdapterBrief({ tier: "free_api", adapter: "zhipu_glm_json_no_thinking", thinking_disabled: true, max_retries: 3, concurrency_limit: 1 }),
    "免费 API · 适配 zhipu_glm_json_no_thinking · 已关闭思考 · 重试 3 次 · 并发 1",
  );
  assert.equal(flowStatusLabel("degraded"), "降级/跳过");
  assert.equal(flowStatusLabel("completed"), "已完成");
});

test("summarizeAgentFlow extracts four phases from timeline", () => {
  const payload = {
    timeline: [
      { step: "planner", status: "completed" },
      {
        step: "agent_summary",
        status: "degraded",
        phases: [
          { id: "task_decomposition", label: "任务拆解", status: "completed", detail: "2 candidates" },
          { id: "model_adaptation", label: "模型适配决策", status: "degraded", detail: "free" },
          { id: "execution", label: "执行推进", status: "completed", detail: "1 batch" },
          { id: "validation", label: "结果校验", status: "completed", detail: "0 dropped" },
        ],
        degrade_path: "已降级：示例",
        evidence: { candidates: 2 },
      },
    ],
  };
  const flow = summarizeAgentFlow(payload);
  assert.equal(flow.phases.length, 4);
  assert.equal(flow.status, "degraded");
  assert.equal(flow.phases[1].label, "模型适配决策");
  assert.equal(flow.degradePath, "已降级：示例");
  assert.equal(flow.evidence.candidates, 2);
  assert.equal(summarizeAgentFlow({ timeline: [] }), null);
});
