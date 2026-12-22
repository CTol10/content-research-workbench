const workspace = document.querySelector("#workspace-content");
const navigation = document.querySelector(".rail nav");
const endpoint = new URL(window.location.href);
endpoint.search = "?watch=1";
let rendered = workspace.innerHTML;
let etag = "";
let pending = false;
let timer;
let pollRequest;

async function poll() {
    window.clearTimeout(timer);
    if (pending) return;
    pollRequest?.abort();
    const controller = new AbortController();
    pollRequest = controller;
    try {
        const response = await fetch(endpoint, {
            headers: etag ? { "If-None-Match": etag } : {},
            signal: controller.signal,
            cache: "no-store",
        });
        if (response.status === 304 || !response.ok) return;
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        if (controller.signal.aborted) return;
        const next = page.querySelector("#workspace-content");
        if (!next) return;
        etag = response.headers.get("ETag") ?? "";
        if (next.innerHTML !== rendered) {
            const open = new Set(Array.from(workspace.querySelectorAll("details[open]"),
                item => item.querySelector("summary")?.textContent));
            const focused = workspace.contains(document.activeElement) ? document.activeElement.value : null;
            rendered = next.innerHTML;
            next.querySelectorAll("details").forEach(item => {
                if (open.has(item.querySelector("summary")?.textContent)) item.open = true;
            });
            workspace.replaceChildren(...next.childNodes);
            if (focused) {
                workspace.querySelector(`button[value="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
            }
        }
        const nextNavigation = page.querySelector(".rail nav");
        if (nextNavigation && nextNavigation.innerHTML !== navigation.innerHTML) {
            navigation.replaceChildren(...nextNavigation.childNodes);
        }
    } catch {
        // A temporary interruption leaves the last task state in place.
    } finally {
        if (pollRequest === controller) timer = window.setTimeout(poll, 2000);
    }
}

workspace.addEventListener("submit", async event => {
    const form = event.target;
    if (!form.matches("[data-collection-action]") || !event.submitter) return;
    event.preventDefault();
    if (pending) return;
    pending = true;
    pollRequest?.abort();
    const credentials = new FormData(form, event.submitter);
    const restore = beginRequestLoading(form, event.submitter);
    const feedback = document.createElement("p");
    feedback.setAttribute("role", "status");
    const buttons = [...form.querySelectorAll("button")];
    buttons.forEach(button => { button.disabled = true; });
    try {
        const response = await fetch(endpoint, { method: "POST", body: credentials });
        if (!response.ok) {
            feedback.textContent = response.status === 409 ? await response.text() : "提交失败，请重试。";
        } else {
            feedback.textContent = "操作已提交，正在同步状态。";
        }
    } catch {
        feedback.textContent = "连接中断，请重试。";
    } finally {
        pending = false;
        restore();
        form.querySelector("[data-request-feedback]")?.remove();
        feedback.setAttribute("data-request-feedback", "");
        form.append(feedback);
        buttons.forEach(button => { button.disabled = false; });
        poll();
    }
});

window.addEventListener("focus", poll);
poll();
