"use strict";

const login = document.querySelector("#login");
const research = document.querySelector("#research");
const logout = document.querySelector("#logout");
const logoutConfirmation = document.querySelector("#logout-confirmation");
const returnToSession = document.querySelector("#return-to-session");
const accountActions = document.querySelector("#account-actions");
const passwordForm = document.querySelector("#change-password");
const statusLine = document.querySelector("#status");
const results = document.querySelector("#results");
const sources = document.querySelector("#sources");
const taskHistory = document.querySelector("#task-history");
const tasks = document.querySelector("#tasks");
const savedEvidence = document.querySelector("#saved-evidence");
const saveEvidence = document.querySelector("#save-evidence");
let token = null;
let sessionRole = null;
let pendingResearch = null;
let switchView = null;
let displayedTask = null;

const localPort = window.location.port;
if (["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname) && /^\d+$/.test(localPort)) {
    document.querySelector("#recovery-hint").textContent =
        "在部署工作台的电脑上打开 PowerShell。下面的命令会按当前端口查找后端。重设其他账号时，替换 aegisops-admin。";
    document.querySelector("#recovery-command").textContent = [
        "$backend = @(docker ps --format '{{.Names}} {{.Ports}}' |",
        "    Where-Object { $_ -match ':" + localPort + "->8000/tcp(,|$)' } |",
        "    ForEach-Object { ($_ -split ' ', 2)[0] })",
        "if ($backend.Count -eq 1) {",
        "    docker exec -it $backend[0] python -B reset_password.py aegisops-admin",
        "} else {",
        "    Write-Host '未找到唯一的后端，请核对端口和容器状态。'",
        "    docker ps --format '{{.Names}} {{.Ports}}'",
        "}",
    ].join("\n");
    document.querySelector("#recovery-fallback").hidden = true;
    document.querySelector("#recovery-example").hidden = true;
}

function status(message, error = false) {
    statusLine.textContent = message;
    statusLine.toggleAttribute("data-error", error);
}

function showSession(active) {
    login.hidden = active;
    research.hidden = !active;
    accountActions.hidden = !active;
    taskHistory.hidden = !active;
    passwordForm.hidden = true;
    passwordForm.reset();
    returnToSession.hidden = true;
    platformSession(active);
    if (!active) login.elements.username.focus();
}

function clearResearch() {
    pendingResearch?.abort();
    research.reset();
    results.hidden = true;
    document.querySelector("#answer").textContent = "";
    sources.replaceChildren();
    displayedTask = null;
    savedEvidence.length = 1;
}

function endSession(message = "", error = false) {
    token = null;
    sessionRole = null;
    switchView = null;
    tasks.replaceChildren();
    clearResearch();
    resetPlatform();
    showSession(false);
    status(message, error);
}

async function requestJson(url, { payload, bearer, signal, method, idempotencyKey } = {}) {
    const multipart = payload instanceof FormData;
    const headers = multipart ? {} : { "Content-Type": "application/json" };
    if (bearer) headers.Authorization = "Bearer " + bearer;
    if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
    const response = await fetch(url, {
        method: method ?? (payload === undefined ? "GET" : "POST"),
        headers, signal, body: multipart ? payload : JSON.stringify(payload),
    });
    if (!response.ok) {
        const problem = new Error("服务暂时不可用，请稍后重试。");
        problem.status = response.status;
        throw problem;
    }
    return response.status === 204 ? null : response.json();
}

async function runExecutionJob(payload, request, onState = () => {}) {
    const idempotencyKey = crypto.randomUUID();
    const base = "/api/executions/jobs";
    let job = await request(base, {payload, idempotencyKey});
    while (["queued", "running", "retrying"].includes(job.state)) {
        onState(job);
        await new Promise(resolve => setTimeout(resolve, 650));
        job = await request(base + "/" + job.id);
    }
    onState(job);
    return job;
}

function post(url, payload, options) {
    return requestJson(url, { ...options, payload });
}

login.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = document.querySelector("#login-submit");
    button.disabled = true;
    returnToSession.disabled = true;
    status("正在登录…");
    const password = login.elements.password.value;
    login.elements.password.value = "";
    try {
        const session = await post("/api/auth/login", {
            username: login.elements.username.value.trim(), password,
        });
        if (switchView) {
            try {
                await post("/api/auth/logout", {}, { bearer: token });
            } catch (error) {
                await post("/api/auth/logout", {}, { bearer: session.access_token }).catch(() => {});
                throw error;
            }
            switchView = null;
            clearResearch();
            resetPlatform();
            tasks.replaceChildren();
        }
        token = session.access_token;
        sessionRole = session.role;
        showSession(true);
        status("");
        if (sessionRole === "admin") {
            refreshTasks();
            refreshSavedEvidence();
        }
    } catch (error) {
        status(error.status === 401 ? "用户名或密码错误。" : error.message, true);
    } finally {
        button.disabled = false;
        returnToSession.disabled = false;
    }
});

async function signOut() {
    const bearer = token;
    if (!bearer) return;
    try {
        await post("/api/auth/logout", {}, { bearer });
        endSession("已退出登录。");
    } catch {
        status("退出请求失败，请重试。", true);
    }
}

logout.addEventListener("click", () => {
    logoutConfirmation.returnValue = "";
    logoutConfirmation.showModal();
});
logoutConfirmation.addEventListener("close", () => {
    if (logoutConfirmation.returnValue === "confirm") signOut();
});
document.querySelector("#switch-account").addEventListener("click", () => {
    switchView = { username: login.elements.username.value, showResults: !results.hidden };
    pendingResearch?.abort();
    research.hidden = true;
    results.hidden = true;
    accountActions.hidden = true;
    platformSession(false);
    taskHistory.hidden = true;
    passwordForm.hidden = true;
    passwordForm.reset();
    login.reset();
    login.hidden = false;
    returnToSession.hidden = false;
    login.elements.username.focus();
    status("登录另一个账号，或返回当前会话。");
});
returnToSession.addEventListener("click", () => {
    if (!switchView) return;
    login.reset();
    login.elements.username.value = switchView.username;
    results.hidden = !switchView.showResults;
    switchView = null;
    showSession(true);
    status("");
});
document.querySelector("#open-password").addEventListener("click", () => {
    pendingResearch?.abort();
    research.hidden = true;
    results.hidden = true;
    platformSession(false);
    passwordForm.hidden = false;
    passwordForm.elements.current_password.focus();
    status("");
});
document.querySelector("#cancel-password").addEventListener("click", () => {
    showSession(true);
    status("");
});

passwordForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const newPassword = passwordForm.elements.new_password.value;
    if (newPassword !== document.querySelector("#confirm-password").value) {
        status("两次输入的新密码不一致。", true);
        return;
    }
    const button = passwordForm.querySelector("button");
    button.disabled = true;
    try {
        await post("/api/auth/change-password", {
            current_password: passwordForm.elements.current_password.value,
            new_password: newPassword,
        }, { bearer: token });
        endSession("密码已修改，请用新密码重新登录。");
    } catch (error) {
        if (error.status === 401 || error.status === 409) {
            endSession("请重新登录后再修改密码。", true);
        } else if (error.status === 422) {
            status("新密码须为 10–30 个字符，至少包含字母、数字、特殊符号中的两类。", true);
        } else {
            status(error.status === 400 ? "请核对当前密码，并使用不同的新密码。" : error.message, true);
        }
    } finally {
        button.disabled = false;
    }
});

function sourceLink(item) {
    try {
        const url = new URL(item.source_url);
        if (url.protocol === "http:" || url.protocol === "https:") {
            const link = document.createElement("a");
            link.href = url.href;
            link.textContent = item.source_type === "stack_overflow" ? "Stack Overflow · " + item.title : "打开 Wiki 来源";
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            return link;
        }
    } catch {
        return null;
    }
    return null;
}

function render(task) {
    const result = task.result;
    const executed = (result.queries ?? []).slice(0, result.attempts);
    document.querySelector("#research-trace").textContent =
        "任务 " + task.id + " · 检索 " + (result.attempts ?? 0) + " 次 · 状态 " +
        result.status + (result.queries?.length ? " · 候选查询：" + result.queries.join(" → ") : "") +
        (executed.length ? " · 实际执行：" + executed.join(" → ") : "") +
        (result.trace_id ? " · Trace ID：" + result.trace_id : "");
    displayedTask = task;
    saveEvidence.hidden = !result.evidence.length;
    const metrics = document.querySelector("#run-metrics");
    const timing = result.metrics;
    metrics.hidden = !timing;
    if (timing) {
        const parts = [];
        if (timing.retrieval_ms !== undefined) parts.push("检索 " + (timing.retrieval_ms / 1000).toFixed(1) + " 秒");
        if (timing.report_ms !== undefined) parts.push("报告 " + (timing.report_ms / 1000).toFixed(1) + " 秒");
        if (timing.saved_evidence_count) parts.push("复用 " + timing.saved_evidence_count + " 条收藏证据");
        if (timing.resumed) parts.push("从证据检查点恢复");
        metrics.textContent = parts.join(" · ");
    }
    document.querySelector("#result-title").textContent = result.report ? "研究报告" : "检索证据";
    document.querySelector("#answer").textContent = result.report?.answer ?? "";
    const evidence = result.report?.citations.length ? result.report.citations : result.evidence;
    sources.replaceChildren();
    for (const item of evidence) {
        const row = document.createElement("li");
        const quote = document.createElement("blockquote");
        quote.textContent = item.quote ?? item.content;
        row.append(quote);
        const link = sourceLink(item);
        if (link) row.append(link);
        if (item.author && item.license) row.append(" · " + item.author + " · " + item.license);
        const origin = item.retrieval ? item : result.evidence?.find(hit =>
            hit.source_url === item.source_url && hit.content?.includes(item.quote));
        if (origin?.retrieval) row.append(rankInfo(origin.retrieval));
        sources.append(row);
    }
    results.hidden = !["research", "tasks"].includes(platformPage) || (!result.report && !evidence.length);
    const labels = {
        evidence_found: "已找到研究证据。",
        no_evidence: "未找到研究证据。",
        insufficient_evidence: "检索证据不足以覆盖问题。",
        tool_failed: "Wiki 检索暂时不可用。",
        planning_failed: "备用查询生成失败。",
        budget_exhausted: "已达到查询次数上限。",
    };
    const publicStatus = {
        unavailable: "公开资料检索暂时不可用。",
        empty: "公开资料未找到结果。",
    };
    status((labels[result.status] ?? "") + (publicStatus[result.public_search] ?? ""),
        ["tool_failed", "planning_failed"].includes(result.status) || result.public_search === "unavailable");
}

async function refreshSavedEvidence() {
    const bearer = token;
    if (!bearer) return;
    try {
        const entries = await requestJson("/api/research/saved-evidence", { bearer });
        if (bearer !== token) return;
        const previous = savedEvidence.value;
        savedEvidence.length = 1;
        for (const entry of entries) {
            const item = document.createElement("option");
            item.value = entry.id;
            item.textContent = entry.question;
            savedEvidence.append(item);
        }
        if (entries.some(entry => entry.id === previous)) savedEvidence.value = previous;
    } catch {
        if (bearer === token) status("收藏证据列表暂时无法加载。", true);
    }
}

saveEvidence.addEventListener("click", async () => {
    const task = displayedTask;
    const bearer = token;
    if (!task || !bearer) return;
    saveEvidence.disabled = true;
    try {
        await requestJson("/api/research/saved-evidence/" + encodeURIComponent(task.id), {
            method: "PUT", bearer,
        });
        if (bearer !== token) return;
        status("证据已收藏。");
        await refreshSavedEvidence();
    } catch {
        if (bearer === token) status("暂时无法收藏证据。", true);
    } finally {
        saveEvidence.disabled = false;
    }
});

async function refreshTasks() {
    const bearer = token;
    if (!bearer) return;
    try {
        const history = await requestJson("/api/research/tasks", { bearer });
        if (token !== bearer) return;
        tasks.replaceChildren();
        if (!history.length) {
            const empty = document.createElement("li");
            empty.textContent = "暂无研究任务。";
            tasks.append(empty);
        }
        for (const task of history) {
            const row = document.createElement("li");
            const question = document.createElement("span");
            question.textContent = task.question;
            const button = document.createElement("button");
            button.type = "button";
            button.className = "plain";
            button.textContent = task.state === "completed" ? "查看" : "继续";
            button.addEventListener("click", () => executeTask(task));
            row.append(question, button);
            tasks.append(row);
        }
    } catch {
        if (token === bearer && !tasks.children.length) {
            const unavailable = document.createElement("li");
            unavailable.textContent = "任务列表暂时无法加载。";
            tasks.append(unavailable);
        }
    }
}

document.querySelector("#refresh-tasks").addEventListener("click", refreshTasks);

async function executeTask(task, payload) {
    if (pendingResearch || !token) return;
    const bearer = token;
    const button = research.querySelector("button");
    const controller = new AbortController();
    const options = { bearer, signal: controller.signal };
    const cancel = document.querySelector("#cancel-research-job");
    cancel.onclick = null;
    pendingResearch = controller;
    button.disabled = true;
    results.hidden = true;
    status("正在读取或继续研究任务…");
    try {
        if (!task) {
            const request = (url, settings = {}) => requestJson(url, {...settings, ...options});
            const job = await runExecutionJob({kind: "research", ...payload}, request, current => {
                task = {id: current.id};
                cancel.hidden = !["queued", "running", "retrying"].includes(current.state);
                cancel.onclick = async () => {
                    try { await request("/api/executions/jobs/" + current.id + "/cancel", {payload: {}}); }
                    catch { if (!controller.signal.aborted) status("无法取消任务，请重试。", true); }
                };
                const labels = {queued: "研究已排队…", running: "正在研究…", retrying: "研究暂时中断，等待重试…"};
                if (labels[current.state]) status(labels[current.state]);
            });
            if (job.state === "completed") render({id: job.id, result: job.result});
            else status(job.state === "cancelled" ? "研究已取消。" : "研究中断，已建立的任务可在任务列表继续。",
                job.state !== "cancelled");
            return;
        }
        const url = "/api/research/tasks/" + encodeURIComponent(task.id);
        const saved = task.state === "completed"
            ? await requestJson(url, options)
            : await post(url + "/run", {}, options);
        if (!controller.signal.aborted) render(saved);
    } catch (error) {
        if (controller.signal.aborted) return;
        if (error.status === 401 || error.status === 403) {
            endSession("登录状态已失效，请重新登录。", true);
        } else if (error.status === 409) {
            status("任务仍在运行，请稍后刷新任务列表。", true);
        } else {
            status(task ? "研究暂时中断，可在任务列表中继续。" : error.message, true);
        }
    } finally {
        if (pendingResearch === controller) {
            pendingResearch = null;
            button.disabled = false;
            cancel.hidden = true;
            cancel.onclick = null;
        }
        if (token === bearer) refreshTasks();
    }
}

research.addEventListener("submit", async (event) => {
    event.preventDefault();
    const question = research.elements.question.value.trim();
    if (!question) {
        status("请输入研究问题。", true);
        return;
    }
    await executeTask(null, {
        question, report: document.querySelector("#report-mode").checked,
        public_query: research.elements.public_query.value.trim() || null,
        saved_evidence_id: savedEvidence.value || null,
    });
});
