const pendingForms = new Map();

function beginRequestLoading(form, button) {
    const status = document.createElement("span");
    status.className = "request-status";
    status.setAttribute("role", "status");
    status.textContent = "正在处理，请稍候…";
    button.after(status);
    button.setAttribute("aria-busy", "true");
    button.setAttribute("aria-disabled", "true");
    pendingForms.set(form, button);
    return () => {
        button.removeAttribute("aria-busy");
        button.removeAttribute("aria-disabled");
        status.remove();
        pendingForms.delete(form);
    };
}

const navigationRequests = new Set();
document.addEventListener("submit", event => {
    const form = event.target;
    if (pendingForms.has(form)) {
        event.preventDefault();
        return;
    }
    const button = event.submitter;
    if (event.defaultPrevented || !button || form.matches("[data-collection-action], [data-download]") ||
        button.matches("[data-download]") ||
        form.querySelector("select[name='action']")?.value.startsWith("download_")) return;

    const restore = beginRequestLoading(form, button);
    navigationRequests.add(restore);
}, true);

window.addEventListener("pageshow", () => {
    navigationRequests.forEach(restore => restore());
    navigationRequests.clear();
});
