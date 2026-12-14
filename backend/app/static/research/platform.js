"use strict";

const element = id => document.getElementById(id);
const labels = {dashboard:"平台概览",research:"Research Agent",ops:"智能运维 Agent",knowledge:"企业知识库",tasks:"研究任务",eval:"Research 评测"};
const root = "/api/knowledge-bases";
let platformPage = "dashboard";
let libraries = [];
let opsSession = crypto.randomUUID();
let ragSessions = new Map();
let currentLibrary = "";

function node(tag, value) {
    const item = document.createElement(tag);
    if (value !== undefined) item.textContent = value;
    return item;
}

function resetPlatform() {
    platformPage = "dashboard";
    libraries = [];
    currentLibrary = "";
    opsSession = crypto.randomUUID();
    ragSessions.clear();
    for (const id of ["dashboard-tasks", "dashboard-ops", "ops-output", "ops-chat-log", "rag-output", "rag-chat-log", "rag-session",
        "retrieval-eval", "index-state", "document-list", "library-details", "library-select", "joint-library", "library-count",
        "eval-metrics", "eval-cases", "eval-method", "eval-status", "eval-current", "eval-baseline", "eval-deltas"]) {
        element(id).replaceChildren();
    }
    element("eval-current").onchange = element("eval-baseline").onchange = null;
    element("eval-comparison").hidden = true;
    for (const id of ["ops-chat-form", "joint-form", "library-form", "upload-form", "rag-form",
        "open-ops-session", "open-rag-session"]) element(id).reset();
    element("ops-output").hidden = element("rag-output").hidden = true;
    element("live-state").textContent = "尚未检测";
    element("live-metrics").hidden = true;
    element("live-metrics").replaceChildren();
}

function platformSession(active) {
    element("platform-nav").hidden = !active;
    for (const item of document.querySelectorAll("[data-admin-only]")) {
        item.hidden = sessionRole !== "admin";
    }
    if (active) showPlatform(platformPage);
    else {
        for (const id of ["dashboard-view", "ops-view", "knowledge-view", "eval-view", "research", "task-history", "results"]) {
            element(id).hidden = true;
        }
    }
}

function showPlatform(page) {
    if (!token) return;
    if (sessionRole !== "admin" && ["research", "tasks", "eval"].includes(page)) page = "dashboard";
    platformPage = page;
    element("page-title").textContent = labels[page];
    for (const id of ["dashboard", "ops", "knowledge", "eval"]) element(id + "-view").hidden = page !== id;
    accountActions.hidden = false;
    passwordForm.hidden = true;
    research.hidden = page !== "research";
    taskHistory.hidden = page !== "tasks" && page !== "research";
    results.hidden = !displayedTask || !["research", "tasks"].includes(page);
    for (const button of element("platform-nav").querySelectorAll("[data-page]")) {
        if (button.dataset.page === page) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
    }
    if (page === "dashboard") loadDashboard();
    if (page === "knowledge" || page === "ops") loadLibraries();
    if (page === "research" || page === "tasks") refreshTasks();
    if (page === "ops") element("ops-session").textContent = "会话 " + opsSession;
    if (page === "eval") loadEvaluation();
}

function metricCard(title, value, description) {
    const card = node("article");
    card.className = "panel";
    card.append(node("h2", title), node("p", value === null ? "未计分" : (value * 100).toFixed(1) + "%"));
    if (value !== null) {
        const bar = node("progress");
        bar.max = 1;
        bar.value = value;
        bar.setAttribute("aria-label", title);
        card.append(bar);
    }
    card.append(node("p", description));
    return card;
}

function evidenceList(title, urls) {
    const list = node("ul");
    for (const source of urls) {
        const row = node("li");
        try {
            const url = new URL(source);
            if (!["https:", "http:"].includes(url.protocol)) throw new Error();
            const link = node("a", source);
            link.href = url.href;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            row.append(link);
        } catch { row.textContent = source; }
        list.append(row);
    }
    return [node("h3", title), urls.length ? list : node("p", "无")];
}

async function loadEvaluation() {
    const bearer = token;
    if (!bearer) return;
    loadRetrievalEval(bearer);
    const statusLabel = element("eval-status");
    statusLabel.textContent = "正在读取评测快照…";
    requestJson("/api/research/evaluations/history", {bearer}).then(rows => {
        if (token === bearer) renderEvaluationHistory(rows);
    }).catch(() => {
        if (token === bearer) element("eval-comparison").hidden = true;
    });
    try {
        const data = await requestJson("/api/research/evaluations/latest", {bearer});
        if (token !== bearer) return;
        const ratio = (hits, total) => total ? hits / total : null;
        element("eval-metrics").replaceChildren(
            metricCard("通过率", ratio(data.passed, data.total), data.passed + " / " + data.total + " 个用例"),
            metricCard("Recall@1", data.recall_at_1, "有标注用例的平均值"),
            metricCard("Recall@5", data.recall_at_5, "有标注用例的平均值"),
            metricCard("引文核验通过率", ratio(data.valid_citations, data.citation_count),
                data.valid_citations + " / " + data.citation_count + " 条引文匹配来源"),
            metricCard("证据不足处理", ratio(data.abstention_passed, data.abstention_total),
                data.abstention_passed + " / " + data.abstention_total + " 个应拒答用例"),
        );
        const grid = element("eval-metrics");
        if (Number.isFinite(data.evidence_correct)) {
            grid.append(metricCard("证据充分性判断", ratio(data.evidence_correct, data.total),
                data.evidence_correct + " / " + data.total + " 个样例符合标注"));
        }
        if (Number.isFinite(data.answer_correct)) {
            grid.append(metricCard("Research 答案正确性", ratio(data.answer_correct, data.total),
                data.answer_correct + " / " + data.total + " 个样例符合预期，平均 " + data.average_duration_ms + " ms"));
        }
        if (data.ops) {
            const ops = data.ops;
            grid.append(
                metricCard("Ops 工具选择", ratio(ops.correct_tool_selections, ops.selection_total),
                    ops.correct_tool_selections + " / " + ops.selection_total + " 个样例选中指定工具"),
                metricCard("Ops 工具执行成功率", ratio(ops.successful_tool_calls, ops.tool_calls),
                    ops.successful_tool_calls + " / " + ops.tool_calls + " 次调用"),
                metricCard("Ops 多轮完成率", ratio(ops.multiturn_completed, ops.multiturn_total),
                    ops.multiturn_completed + " / " + ops.multiturn_total + " 个案例"),
            );
            const usage = node("article");
            usage.className = "panel";
            usage.append(node("h2", "Ops 耗时与 Token"),
                node("p", "平均任务耗时 " + ops.average_duration_ms + " ms"),
                node("p", ops.input_tokens === null ? "模型未返回完整 Token 计数"
                    : "输入 " + ops.input_tokens + "，输出 " + ops.output_tokens + " Token"),
                node("p", ops.estimated_cost_usd === null ? "未配置费率或用量不足，未估算成本"
                    : "估算成本 USD " + ops.estimated_cost_usd.toFixed(6)));
            grid.append(usage);
        }
        element("eval-method").textContent = "Recall@K = 前 K 条去重来源命中的相关标注数 ÷ 相关标注总数。" +
            "当前有 " + data.labeled_cases + " 个带标注用例。该分数仅代表这套样例。";
        const cases = element("eval-cases");
        cases.replaceChildren();
        if (data.ops) {
            for (const item of data.ops.cases) {
                const row = node("details");
                row.className = "panel";
                row.append(node("summary", "Ops · " + item.case + " · " + item.duration_ms + " ms"),
                    node("p", "预期工具 " + item.expected_tool),
                    node("p", "实际工具 " + (item.actual_tools.join("、") || "无")),
                    node("p", "预期指标" + (item.expected_data_returned ? "已返回" : "未返回")));
                cases.append(row);
            }
        }
        for (const item of data.cases) {
            const row = node("details");
            row.className = "panel";
            const recall = item.recall_at_5;
            const title = item.case + " · " + (item.passed ? "通过" : "失败") + " · " +
                item.duration_ms + " ms · Recall@5 " + (recall ? recall.matched + "/" + recall.relevant : "不计分");
            row.append(node("summary", title), node("p", item.question),
                ...evidenceList("人工标注来源", item.relevant_sources),
                ...evidenceList("召回来源（排序后）", item.retrieved_sources));
            for (const failure of item.failures) row.append(node("p", failure));
            cases.append(row);
        }
        statusLabel.textContent = (data.dataset ? data.version + " · " + data.dataset + " · " : "") +
            "评测完成于 " + new Date(data.evaluated_at).toLocaleString();
    } catch (error) {
        if (token !== bearer) return;
        statusLabel.textContent = error.status === 404 ? "暂无已运行的评测。" : "暂时无法读取评测结果。";
    }
}

const metricNames = {
    pass_rate: "通过率", recall_at_1: "Recall@1", recall_at_5: "Recall@5",
    evidence_accuracy: "证据充分性判断", answer_accuracy: "答案正确性",
    mean_duration_ms: "Research 平均耗时", input_tokens: "Research 输入 Token",
    output_tokens: "Research 输出 Token", estimated_cost_usd: "Research 估算成本",
    tool_selection_accuracy: "Ops 工具选择准确率", tool_success_rate: "Ops 工具执行成功率",
    multiturn_accuracy: "Ops 多轮任务完成率", ops_mean_duration_ms: "Ops 平均耗时",
    ops_input_tokens: "Ops 输入 Token", ops_output_tokens: "Ops 输出 Token",
    ops_estimated_cost_usd: "Ops 估算成本",
};

function renderEvaluationHistory(rows) {
    const view = element("eval-comparison");
    view.hidden = !rows.length;
    if (!rows.length) return;
    const current = element("eval-current");
    const baseline = element("eval-baseline");
    const target = element("eval-deltas");
    const option = row => {
        const label = row.version + " · " + row.dataset + " · " + new Date(row.evaluated_at).toLocaleString();
        const item = node("option", label);
        item.value = row.id;
        return item;
    };
    const format = (key, value) => {
        if (key.includes("accuracy") || key.endsWith("_rate") || key.startsWith("recall_")) {
            return (value * 100).toFixed(1) + "%";
        }
        if (key.endsWith("_usd")) return "USD " + value.toFixed(6);
        return value + (key.endsWith("_ms") ? " ms" : "");
    };
    const showDelta = (key, value) => {
        if (Math.abs(value) < 1e-10) return "0";
        if (key.includes("accuracy") || key.endsWith("_rate") || key.startsWith("recall_")) {
            return (value > 0 ? "+" : "") + (100 * value).toFixed(1) + " 个百分点";
        }
        return (value > 0 ? "+" : "−") + format(key, Math.abs(value));
    };
    const render = () => {
        const selected = rows.find(row => row.id === current.value);
        const prior = rows.find(row => row.id === baseline.value);
        const metrics = node("dl");
        metrics.className = "metric-grid";
        for (const [key, value] of Object.entries(selected.metrics)) {
            const before = prior?.metrics[key];
            const comparison = Number.isFinite(before) ? "（基线 " + format(key, before) + "，变化 " +
                showDelta(key, value - before) + "）" : "";
            metrics.append(node("dt", metricNames[key]), node("dd", format(key, value) + comparison));
        }
        const details = node("details");
        details.append(node("summary", selected.passed + " / " + selected.total + " 个用例通过"));
        for (const item of selected.cases) {
            details.append(node("p", item.case + (item.passed ? " · 通过" : " · 失败") +
                (item.failures.length ? " · " + item.failures.join("；") : "")));
        }
        target.replaceChildren(metrics, details);
    };
    const updateBaselines = () => {
        const selected = rows.find(row => row.id === current.value);
        const comparable = rows.filter(row => row.id !== selected.id && row.dataset === selected.dataset);
        baseline.replaceChildren(...(comparable.length ? comparable.map(option) : [node("option", "暂无同数据集的基线")]));
        baseline.disabled = !comparable.length;
        render();
    };
    current.replaceChildren(...rows.map(option));
    current.onchange = updateBaselines;
    baseline.onchange = render;
    updateBaselines();
}

element("refresh-eval").addEventListener("click", loadEvaluation);

document.querySelectorAll("[data-page]").forEach(button => button.addEventListener("click", () => {
    status("");
    showPlatform(button.dataset.page);
}));
document.querySelector(".brand").addEventListener("click", event => {
    event.preventDefault();
    showPlatform("dashboard");
});

async function perform(control, job, message = "正在请求…") {
    const bearer = token;
    if (!bearer) return;
    if (control) control.disabled = true;
    status(message);
    const request = async (url, options = {}) => {
        const value = await requestJson(url, { ...options, bearer });
        if (bearer !== token) throw new Error("会话已切换");
        return value;
    };
    try {
        await job(request);
        if (bearer === token) status("已完成。");
    } catch (error) {
        if (bearer !== token) return;
        if (error.status === 401) endSession("登录已过期，请重新登录。", true);
        else status(error.message, true);
    } finally {
        if (control) control.disabled = false;
    }
}

function optionList(select, items, selected) {
    select.replaceChildren(...items.map(item => {
        const option = node("option", item.name);
        option.value = item.id;
        return option;
    }));
    if (items.some(item => String(item.id) === selected)) select.value = selected;
}

async function loadLibraries() {
    const bearer = token;
    try {
        const result = await requestJson(root, { bearer });
        if (bearer !== token) return;
        libraries = result;
        optionList(element("library-select"), result, currentLibrary);
        optionList(element("joint-library"), result, element("joint-library").value);
        currentLibrary = element("library-select").value;
        if (platformPage === "knowledge") loadDocuments();
    } catch {
        if (bearer === token) status("无法读取知识库列表。", true);
    }
}

async function loadDashboard() {
    const bearer = token;
    const values = await Promise.allSettled([root, "/api/research/tasks", "/api/agent/diagnostics"]
        .map(url => url === "/api/research/tasks" && sessionRole !== "admin"
            ? Promise.resolve([]) : requestJson(url, { bearer })));
    if (bearer !== token) return;
    element("library-count").textContent = values[0].status === "fulfilled" ? values[0].value.length + " 个知识库" : "暂无法读取";
    const targets = ["dashboard-tasks", "dashboard-ops"];
    targets.forEach((id, index) => {
        const result = values[index + 1];
        element(id).replaceChildren();
        if (result.status !== "fulfilled" || !result.value.length) {
            element(id).append(node("li", result.status === "fulfilled" ? "暂无记录" : "暂无法读取"));
            return;
        }
        for (const item of result.value.slice(0, 5)) {
            const row = node("li");
            const button = node("button", item.question);
            button.className = "plain";
            button.addEventListener("click", () => {
                showPlatform(index === 0 ? "tasks" : "ops");
                if (index === 0) executeTask(item);
                else renderDiagnosis(item, element("ops-output"));
            });
            row.append(button);
            element(id).append(row);
        }
    });
}

function renderDiagnosis(result, target) {
    const trace = result.trace_id ? node("p", "Trace ID " + result.trace_id) : null;
    target.hidden = false;
    const metrics = result.metrics ?? {};
    target.replaceChildren(node("h2", result.abstained ? "证据不足 · 已拒答" : metrics.model_calls === 0 ? "诊断结果" : "模型结论"));
    if (trace) {
        trace.className = "run-summary";
        target.append(trace);
    }
    const summary = [
        ["模型调用", metrics.model_calls, " 次"],
        ["模型耗时", metrics.model_ms, " ms"],
        ["Agent 耗时", metrics.duration_ms, " ms"],
        ["知识库检索", metrics.retrieval_ms, " ms"],
    ].filter(([,value]) => Number.isFinite(value)).map(([label,value,unit]) => label + " " + value + unit);
    if (summary.length) {
        const meta = node("p", summary.join(" · "));
        meta.className = "run-summary";
        target.append(meta);
    }
    if (result.stopped_by_limit) target.append(node("p", "已达到工具调用预算。"));
    for (const line of (result.answer ?? "").split(/\n+/).filter(Boolean)) {
        const paragraph = node("p");
        line.replace(/^#{1,6}\s+/, "").split(/(\*\*[^*]+\*\*)/).forEach(part => {
            paragraph.append(part.startsWith("**") && part.endsWith("**")
                ? node("strong", part.slice(2, -2)) : document.createTextNode(part));
        });
        target.append(paragraph);
    }
    if (result.tool_calls) {
        target.append(node("h3", "实时工具记录（" + result.tool_calls.length + "）"));
        for (const call of result.tool_calls) {
            const details = node("details");
            const time = Number.isFinite(call.duration_ms) ? " · " + call.duration_ms + " ms" : "";
            const summary = node("summary", call.tool_name + (call.success ? " · 成功" : " · 失败") + time);
            if (!call.success) summary.className = "diagnostic-failed";
            details.append(summary, node("pre", JSON.stringify(call.result, null, 2)));
            target.append(details);
        }
    }
    if (result.sources?.length) {
        target.append(node("h3", "知识库资料"));
        for (const hit of result.sources) {
            const details = node("details");
            details.append(node("summary", `文档 ${hit.document_id} / 片段 ${hit.chunk_index} · ${hit.retrieval ? "排名 " + hit.retrieval.rank : (hit.distance ?? "")}`),
                node("blockquote", hit.content));
            if (hit.supporting_quote) details.append(node("p", "核验原文 · " + hit.supporting_quote));
            if (hit.retrieval) details.append(rankInfo(hit.retrieval));
            target.append(details);
        }
    }
}

const redisMetricLabels = {
    connected:"连接状态", used_memory_human:"内存使用", used_memory_peak_human:"历史峰值",
    maxmemory_human:"最大内存配置", mem_fragmentation_ratio:"内存碎片率",
    redis_version:"Redis 版本", uptime_in_seconds:"运行秒数", connected_clients:"当前连接数",
    blocked_clients:"阻塞客户端",
};

function showRedisMetrics(call) {
    const list = element("live-metrics");
    list.replaceChildren();
    const data = call?.result?.data ?? {};
    for (const [key, label] of Object.entries(redisMetricLabels)) {
        if (!Object.hasOwn(data, key)) continue;
        const value = key === "connected" ? (data[key] ? "正常" : "异常")
            : key === "maxmemory_human" && data.maxmemory === 0 ? "未限制" : data[key];
        list.append(node("dt", label), node("dd", value));
    }
    list.hidden = !list.children.length;
}

for (const button of document.querySelectorAll("[data-tool]")) button.addEventListener("click", () => {
    perform(button, async request => {
        element("live-state").textContent = "正在检测…";
        showRedisMetrics(null);
        try {
            const result = await request("/api/agent/diagnostics/redis/" + button.dataset.tool, { payload: {} });
            const call = result.tool_calls.find(item => item.tool_name === button.dataset.tool && item.success);
            element("live-state").textContent = call ? "已获得实时指标" : "未获得所选工具的成功结果";
            showRedisMetrics(call);
            renderDiagnosis(result, element("ops-output"));
        } catch (error) {
            element("live-state").textContent = "检测失败";
            throw error;
        }
    });
});

function submit(id, job) {
    element(id).addEventListener("submit", event => {
        event.preventDefault();
        perform(event.submitter ?? element(id).querySelector("button"), job);
    });
}

submit("ops-chat-form", async request => {
    const question = element("ops-question").value.trim();
    if (!question) throw new Error("请输入运维问题。");
    const session = opsSession;
    const cancel = element("cancel-ops-job");
    let job;
    try {
        job = await runExecutionJob({kind: "ops_chat", question, session_id: session}, request, current => {
            cancel.hidden = !["queued", "running", "retrying"].includes(current.state);
            cancel.onclick = async () => {
                try { await request("/api/executions/jobs/" + current.id + "/cancel", {payload: {}}); }
                catch { status("无法取消任务，请重试。", true); }
            };
        });
    } finally {
        cancel.hidden = true;
        cancel.onclick = null;
    }
    if (job.state === "cancelled") throw new Error("运维对话已取消。");
    if (job.state !== "completed") throw new Error("运维对话执行失败，请重试。");
    const result = job.result;
    if (session !== opsSession) return;
    element("ops-chat-log").textContent += `\n你：${question}\nOps：${result.answer}\n`;
    element("ops-question").value = "";
    renderDiagnosis(result, element("ops-output"));
});

function transcript(messages) {
    return messages.length
        ? messages.map(message => (message.role === "user" ? "你：" : "Agent：") + message.content).join("\n\n")
        : "暂无对话记录。";
}

const opsHistoryPath = session => "/api/agent/chat/sessions/" + encodeURIComponent(session);
const ragHistoryPath = (path, session) => path + "/chat/sessions/" + encodeURIComponent(session);

submit("open-ops-session", async request => {
    const session = element("ops-session-input").value.trim();
    const messages = await request(opsHistoryPath(session));
    if (!messages.length) throw new Error("此会话没有历史记录，或已过期。");
    opsSession = session;
    element("ops-session").textContent = "会话 " + session;
    element("ops-chat-log").textContent = transcript(messages);
    element("ops-output").hidden = true;
});
function newOpsSession() {
    opsSession = crypto.randomUUID();
    element("ops-session").textContent = "会话 " + opsSession;
    element("ops-chat-log").replaceChildren();
    element("ops-question").value = "";
    element("ops-output").hidden = true;
}
element("new-ops-session").addEventListener("click", newOpsSession);
element("clear-ops-session").addEventListener("click", event => {
    if (element("ops-chat-form").querySelector("button").disabled || !window.confirm("清空当前 Ops 会话？")) return;
    const session = opsSession;
    perform(event.currentTarget, async request => {
        await request(opsHistoryPath(session), {method:"DELETE"});
        if (opsSession === session) newOpsSession();
    });
});
submit("joint-form", async request => {
    const id = element("joint-library").value;
    if (!id) throw new Error("请选择知识库。");
    const runId = crypto.randomUUID();
    const started = performance.now();
    const result = await request("/api/agent/knowledge-bases/" + id + "/run", {
        payload: {question: element("joint-question").value.trim(), mode: element("joint-mode").value},
    });
    const output = element("ops-output");
    renderDiagnosis(result, output);
    output.append(node("p", "本次诊断 " + runId + " · 请求耗时 " + ((performance.now() - started) / 1000).toFixed(1) + " 秒"));
});

function libraryPath() {
    if (!currentLibrary) throw new Error("请先选择知识库。");
    return root + "/" + currentLibrary;
}

async function loadDocuments() {
    const id = currentLibrary;
    const bearer = token;
    refreshIndex(id, bearer);
    const list = element("document-list");
    const library = libraries.find(item => String(item.id) === id);
    element("library-details").textContent = library
        ? [library.name, library.description, new Date(library.created_at).toLocaleDateString()].filter(Boolean).join(" · ")
        : "请选择或创建知识库";
    list.replaceChildren();
    if (!id) return;
    list.append(node("li", "正在读取文档…"));
    try {
        const path = root + "/" + id + "/documents";
        const result = await requestJson(path, {bearer});
        if (bearer !== token || currentLibrary !== id) return;
        list.replaceChildren();
        if (!result.length) list.append(node("li", "暂无文档"));
        else list.append(node("li", result.length + " 份文档"));
        for (const doc of result) {
            const row = node("li", doc.original_filename + " · " + doc.status + (doc.error_message ? " · " + doc.error_message : ""));
            const actions = node("div");
            actions.className = "actions";
            const process = node("button", "处理");
            const remove = node("button", "删除");
            remove.className = "danger";
            process.addEventListener("click", () => perform(process, async request => {
                try {
                    const processed = await request(path + "/" + doc.id + "/process", {payload: {}});
                    if (processed.status === "failed") throw new Error(processed.error_message || "文档处理失败");
                } finally { await loadDocuments(); }
            }, "正在切分并建立索引…"));
            remove.addEventListener("click", () => {
                if (window.confirm("确认删除这份文档及索引？")) perform(remove, async request => {
                    await request(path + "/" + doc.id, {method:"DELETE"});
                    await loadDocuments();
                });
            });
            actions.append(process, remove);
            row.append(actions);
            list.append(row);
        }
    } catch {
        if (bearer === token && currentLibrary === id) list.replaceChildren(node("li", "无法读取文档"));
    }
}
element("library-select").addEventListener("change", event => {
    currentLibrary = event.target.value;
    element("rag-output").hidden = true;
    element("rag-chat-log").replaceChildren();
    element("rag-session").textContent = ragSessions.get(currentLibrary) ?? "";
    loadDocuments();
});
const libraryPayload = () => ({name:element("library-name").value.trim(),description:element("library-description").value.trim()});
submit("library-form", async request => {
    const library = await request(root, {payload:libraryPayload()});
    currentLibrary = String(library.id);
    await loadLibraries();
});
element("rename-library").addEventListener("click", event => perform(event.currentTarget, async request => {
    await request(libraryPath(), {method:"PATCH",payload:libraryPayload()});
    await loadLibraries();
}));
element("delete-library").addEventListener("click", event => {
    if (currentLibrary && window.confirm("确认删除此知识库？")) perform(event.currentTarget, async request => {
        await request(libraryPath(), {method:"DELETE"});
        await loadLibraries();
    });
});
submit("upload-form", async request => {
    const payload = new FormData();
    payload.append("file", element("upload-file").files[0]);
    await request(libraryPath() + "/documents", {payload});
    element("upload-form").reset();
    await loadDocuments();
});
submit("rag-form", async request => {
    const id = currentLibrary;
    const path = libraryPath();
    const payload = searchPayload();
    const multi = element("rag-multiturn").checked;
    if (multi) {
        if (!ragSessions.has(id)) ragSessions.set(id, crypto.randomUUID());
        Object.assign(payload, {session_id:ragSessions.get(id),isolated_session:true});
    }
    const result = await request(path + (multi ? "/chat" : "/qa"), {payload});
    if (id !== currentLibrary) return;
    if (multi) {
        if (ragSessions.get(id) !== payload.session_id) return;
        const messages = await request(ragHistoryPath(path, payload.session_id));
        if (id !== currentLibrary || ragSessions.get(id) !== payload.session_id) return;
        element("rag-session").textContent = "会话 " + payload.session_id;
        element("rag-chat-log").textContent = transcript(messages);
    }
    renderDiagnosis(result, element("rag-output"));
});
submit("open-rag-session", async request => {
    const id = currentLibrary;
    const path = libraryPath();
    const session = element("rag-session-input").value.trim();
    const messages = await request(ragHistoryPath(path, session));
    if (!messages.length) throw new Error("此会话没有历史记录，或已过期。");
    if (id !== currentLibrary) return;
    ragSessions.set(id, session);
    element("rag-multiturn").checked = true;
    element("rag-session").textContent = "会话 " + session;
    element("rag-chat-log").textContent = transcript(messages);
    element("rag-output").hidden = true;
});
element("clear-rag-session").addEventListener("click", event => {
    const id = currentLibrary;
    const session = ragSessions.get(id);
    if (!session || element("rag-form").querySelector("button").disabled
        || !window.confirm("清空当前知识库的这个会话？")) return;
    const path = libraryPath();
    perform(event.currentTarget, async request => {
        await request(ragHistoryPath(path, session), {method:"DELETE"});
        if (ragSessions.get(id) === session) ragSessions.delete(id);
        if (id === currentLibrary && !ragSessions.has(id)) {
            element("rag-chat-log").replaceChildren();
            element("rag-session").replaceChildren();
            element("rag-output").hidden = true;
        }
    });
});
element("new-rag-session").addEventListener("click", () => {
    ragSessions.delete(currentLibrary);
    element("rag-chat-log").replaceChildren();
    element("rag-session").replaceChildren();
    element("rag-output").hidden = true;
    status("下一条消息将开启新会话。");
});


// A shared receipt for QA, Ops and Wiki evidence.
function rankInfo(r) {
    const box = node("div");
    box.className = "rank-info";
    const fmt = n => n == null ? "—" : n.toFixed(4);
    box.append(node("strong", r.mode.toUpperCase() + " · #" + r.rank + (r.rrf_score == null ? "" : " · RRF " + fmt(r.rrf_score))));
    if (r.rerank_status === "applied") {
        box.append(node("strong", "Cross-Encoder · 第 " + r.rrf_rank + " → " + r.rank + " 名 · 模型排名 " + r.model_rank + " · 原始分 " + fmt(r.rerank_score)),
            node("span", "精排 " + r.rerank_count + " 条 · " + r.channel_ms.rerank + " ms"));
    } else if (r.rerank_status === "fallback") {
        box.append(node("strong", "精排不可用，已保留融合排名"));
    } else if (r.rerank_status === "skipped" && r.candidates < 2) {
        box.append(node("span", "仅一个候选，无需精排"));
    }
    if (r.policy) box.append(node("span", [
        r.mode === "bm25" ? "关键词过滤" : "相似度阈值 " + r.threshold,
        r.exact_override ? "关键词覆盖达标" : null,
        r.mode === "hybrid" ? "关键词权重 " + r.lexical_weight.toFixed(2) : null,
        "有效词覆盖 " + Math.round(r.lexical_coverage * 100) + "%"
    ].filter(Boolean).join(" · ")));
    for (const [key, label, score] of [["bm25","关键词",r.bm25_score],["vector","语义",r.similarity]]) {
        if (r.channel_ms[key] === undefined) continue;
        box.append(node("span", label + " #" + (r[key + "_rank"] ?? "—") + " · 分数 " + fmt(score)
            + " · " + r[key + "_count"] + " 条 · " + r.channel_ms[key] + " ms"));
    }
    box.append(node("span", "去重后 " + r.candidates + " 条 · 检索 " + r.duration_ms + " ms · 索引 " + r.version.slice(0,8)));
    if (r.failed.length) box.append(node("strong", "已降级，失败通道 " + r.failed.join(", ")));
    return box;
}

let indexRequest = 0;
async function refreshIndex(id, bearer, rebuild = false) {
    const seq = ++indexRequest;
    const button = element("rebuild-index");
    const label = element("index-state");
    button.disabled = true;
    label.textContent = id ? (rebuild ? "正在重建…" : "正在核对索引…") : "请选择知识库";
    if (!id) return;
    const active = () => seq === indexRequest && token === bearer && currentLibrary === id;
    try {
        const data = await requestJson(root + "/" + id + "/index" + (rebuild ? "/rebuild" : ""),
            {bearer, method: rebuild ? "POST" : "GET"});
        if (!active()) return;
        label.textContent = [data.sql_consistent === false ? "MySQL 与向量库不一致，请使用 /index/repair 修复" : data.consistent ? "双路一致" : "索引不一致，请重建", data.documents + " 份文档",
            data.vectors + " 向量", data.chunks + " 片段", data.terms + " 词项", data.version.slice(0,8)].join(" · ");
    } catch {
        if (active()) label.textContent = "索引操作失败，请刷新后重试。";
    } finally {
        if (active()) button.disabled = false;
    }
}

element("rebuild-index").onclick = () => refreshIndex(currentLibrary, token, true);
function searchPayload() {
    return {question: element("rag-question").value.trim(), mode: element("rag-mode").value};
}
element("preview-search").onclick = event => perform(event.currentTarget, async request => {
    const id = currentLibrary;
    const payload = searchPayload();
    if (!payload.question) throw new Error("请输入检索内容。");
    const hits = await request(libraryPath() + "/search", {payload});
    if (id !== currentLibrary) return;
    const target = element("rag-output");
    target.hidden = false;
    target.replaceChildren(node("h2", "检索预览 · " + hits.length + " 条"));
    if (!hits.length) target.append(node("p", "没有达到相关性要求的片段。请检查文档处理状态或补充具体关键词。"));
    for (const hit of hits) {
        target.append(node("h3", "文档 " + hit.metadata.document_id + " / 片段 " + hit.metadata.chunk_index),
            rankInfo(hit.retrieval), node("blockquote", hit.content));
    }
});

async function loadRetrievalEval(bearer) {
    const target = element("retrieval-eval");
    target.textContent = "正在读取基准…";
    try {
        const runs = await requestJson("/api/research/evaluations/retrieval", {bearer});
        if (token !== bearer) return;
        if (!runs.length) {
            target.textContent = "尚无结果。在后端执行 python -B evaluate_retrieval.py 生成基准。";
            return;
        }
        const picker = node("select");
        picker.setAttribute("aria-label", "检索评测数据集");
        for (const [i, item] of runs.entries()) {
            if (runs.findIndex(other => other.digest === item.digest) !== i) continue;
            const option = node("option", item.dataset + " · " + item.queries + " 条");
            option.value = i;
            picker.append(option);
        }
        const draw = () => {
            if (token !== bearer) return;
            renderRetrievalRun(target, picker, runs[Number(picker.value)], runs);
        };
        picker.onchange = draw;
        draw();
    } catch {
        if (token === bearer) target.textContent = "基准数据读取失败。";
    }
}

function renderRetrievalRun(target, picker, run, runs) {
    const prior = runs.find(item => item !== run && item.digest === run.digest && item.model === run.model
        && item.policy !== run.policy);
    const percent = n => (100*n).toFixed(1) + "%";
    target.replaceChildren(picker, node("p", [run.dataset, run.digest.slice(0,8), run.documents + " 篇样本",
        run.queries + " 条查询", run.model, "RRF k=" + run.rrf_k, new Date(run.created).toLocaleString()].join(" · ")));
    if (run.reranker) target.append(node("p", run.provenance + " · " + run.reranker + " · Top " + run.window + (run.rank_weight ? " · 精排名次权重 " + run.rank_weight : "")
        + " · 实际精排 " + run.summary.hybrid.reranked_queries + " 条查询"));
    const table = node("table");
    const head = table.createTHead().insertRow();
    const columns = {"recall_1":"Recall@1","recall_5":"Recall@5","recall_10":"Recall@10",
        "precision_5":"P@5","mrr_10":"MRR@10","ndcg_10":"NDCG@10","p50_ms":"P50 ms","p95_ms":"P95 ms"};
    for (const label of ["策略",...Object.values(columns),"负例拒答","正例误拒"]) head.append(node("th", label));
    const body = table.createTBody();
    const cases = node("div");
    for (const [mode, scores] of Object.entries(run.summary)) {
        const row = body.insertRow();
        row.append(node("th", mode === "hybrid" && run.reranker ? "RRF + 精排" : mode.toUpperCase()));
        for (const k of Object.keys(columns)) {
            const cell = row.insertCell();
            cell.textContent = k.endsWith("_ms") ? scores[k].toFixed(2) : percent(scores[k]);
            if (!k.endsWith("_ms")) cell.style.setProperty("--fill", percent(scores[k]));
        }
        row.insertCell().textContent = (run.negatives - scores.negative_hits) + "/" + run.negatives;
        row.insertCell().textContent = (scores.false_rejections ?? "—") + "/" + (run.queries - run.negatives);
        const detail = node("details");
        detail.append(node("summary", (mode === "hybrid" && run.reranker ? "RRF + 精排" : mode.toUpperCase()) + " · 前五未召全 " + scores.misses.length + " 条"));
        const labels = {term:"术语",zh:"中文",semantic:"语义",mixed:"混合表达",multi:"多来源"};
        detail.append(node("p", "分组 Recall@5 · " + Object.entries(scores.groups).map(([g,v]) => labels[g] + " " + percent(v)).join(" · ")));
        for (const miss of scores.misses) detail.append(node("p", miss.query + " ｜ 标注 " + miss.relevant.join(", ") + " ｜ 前五 " + (miss.ranking.slice(0,5).join(", ") || "无")));
        cases.append(detail);
    }
    const scroll = node("div");
    scroll.className = "score-scroll";
    scroll.append(table);
    target.append(scroll, node("p", "正例按查询宏平均。拒答按无候选计，正例误拒计零分。耗时含查询编码，不含生成和网络。"));
    if (run.summary.rrf || prior) {
        const before = run.summary.rrf ?? prior.summary.hybrid, after = run.summary.hybrid;
        target.append(node("h3", run.summary.rrf ? "同批查询 · 精排前 → 精排后" : "历史混合检索对比"),
            node("p", "Recall@1 " + percent(before.recall_1) + " → " + percent(after.recall_1)
                + " · 中英混合 Recall@5 " + percent(before.groups.mixed) + " → " + percent(after.groups.mixed)
                + " · P95 " + before.p95_ms + " → " + after.p95_ms + " ms"),
            node("p", "语义改写 Recall@5 " + percent(before.groups.semantic) + " → " + percent(after.groups.semantic)
                + " · 负例拒答 " + (run.negatives - before.negative_hits) + " → " + (run.negatives - after.negative_hits)
                + " · 正例误拒 " + before.false_rejections + " → " + after.false_rejections));
    }
    if (prior) target.append(node("p", "同语料基线 " + new Date(prior.created).toLocaleString() + " · Recall@5 变化（百分点） " +
        Object.keys(run.summary).filter(k => prior.summary[k]).map(k => k + " " + ((run.summary[k].recall_5 - prior.summary[k].recall_5)*100).toFixed(2)).join(" · ")));
    target.append(cases);
}
