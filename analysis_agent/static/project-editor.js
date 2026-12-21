const plan = document.querySelector("#plan");
let project = JSON.parse(document.querySelector("#project-data").textContent);
const evaluation = JSON.parse(document.querySelector("#evaluation-options").textContent);
const searchPlatforms = JSON.parse(document.querySelector("#search-platforms").textContent);
const directionPresets = JSON.parse(document.querySelector("#direction-presets").textContent);
const editor = document.createElement("div");
const sourceEditor = document.querySelector("#source-editor");
const searchEditor = document.querySelector("#search-editor");
const taskSummary = document.querySelector("#task-summary");
const taskGoal = document.querySelector("#task-goal");
const advanced = document.createElement("details");
const summary = document.createElement("summary");
const jsonError = document.createElement("p");
summary.textContent = "编辑 JSON";
jsonError.setAttribute("role", "alert");
jsonError.hidden = true;
plan.before(editor, advanced);
advanced.append(summary, jsonError, plan);

function field(parent, title, value, update, multiline = false) {
    const label = document.createElement("label");
    label.textContent = title;
    const input = document.createElement(multiline ? "textarea" : "input");
    input.value = value;
    input.addEventListener("input", () => {
        update(input.value);
        save();
    });
    label.append(input);
    parent.append(label);
}

function button(parent, title, action) {
    const node = document.createElement("button");
    node.className = "secondary";
    node.type = "button";
    node.textContent = title;
    node.addEventListener("click", () => {
        action();
        save();
        render();
    });
    parent.append(node);
}

function lines(value) {
    return value.split("\n").map(item => item.trim()).filter(Boolean);
}

function nextKey(values, prefix) {
    let index = 1;
    while (Object.hasOwn(values, prefix + index)) index += 1;
    return prefix + index;
}

function save() {
    plan.value = JSON.stringify(project, null, 2);
    renderSummary();
}

function renderSummary() {
    taskSummary.replaceChildren();
    const fields = [
        ["关注人群", project.audience],
        ["讨论范围", project.scope],
        ["关注主题", Object.values(project.directions).map(direction => direction.name).filter(Boolean).join("、")],
    ];
    for (const [title, value] of fields) {
        if (!value) continue;
        const row = document.createElement("p");
        const label = document.createElement("strong");
        label.textContent = title;
        row.append(label, document.createTextNode(value));
        taskSummary.append(row);
    }
    taskSummary.hidden = !taskSummary.childElementCount;
}

const evaluationStatus = document.querySelector("#candidate-evaluation-status");
if (evaluationStatus) {
    const markEdited = () => { evaluationStatus.textContent = "草稿已编辑，保存前可重新核对评测配置。"; };
    editor.addEventListener("input", markEdited);
    editor.addEventListener("click", event => {
        if (event.target.closest("button")) markEdited();
    });
    plan.addEventListener("input", markEdited);
}

function render() {
    editor.replaceChildren();
    sourceEditor.replaceChildren();
    searchEditor.replaceChildren();
    taskGoal.replaceChildren();
    field(taskGoal, "分析目标", project.goal, value => project.goal = value);
    renderSummary();
    field(editor, "目标人群", project.audience, value => project.audience = value);
    field(editor, "内容范围", project.scope, value => project.scope = value, true);
    field(editor, "项目评价标准", project.standards ?? "", value => project.standards = value, true);
    const scoring = document.createElement("details");
    const scoringTitle = document.createElement("summary");
    scoringTitle.textContent = "评测综合分权重";
    scoring.append(scoringTitle);
    for (const [key, title] of Object.entries(evaluation.labels)) {
        const weights = project.evaluation_weights ?? evaluation.defaults;
        field(scoring, title, weights[key] ?? 0, value => {
            project.evaluation_weights ??= {...evaluation.defaults};
            project.evaluation_weights[key] = Number(value);
        });
        const input = scoring.lastElementChild.querySelector("input");
        input.type = "number";
        input.min = 0;
        input.max = 100;
        input.step = "any";
    }
    editor.append(scoring);
    field(searchEditor, "搜索词（每行一条）", (project.queries ?? []).join("\n"), value => project.queries = lines(value), true);
    const freshness = project.search_freshness ?? "";
    const timeLabel = document.createElement("label");
    timeLabel.textContent = "搜索时间";
    const timeSelect = document.createElement("select");
    timeSelect.id = "search-freshness";
    timeLabel.htmlFor = timeSelect.id;
    const periods = {"": "不限时间", pd: "近一天", pw: "近一周", pm: "近一个月", py: "近一年", custom: "自定义日期"};
    for (const [key, name] of Object.entries(periods)) timeSelect.add(new Option(name, key));
    timeSelect.value = Object.hasOwn(periods, freshness) ? freshness : "custom";
    searchEditor.append(timeLabel, timeSelect);
    const dates = document.createElement("div");
    dates.hidden = timeSelect.value !== "custom";
    const [start = "", end = ""] = freshness.includes("to") ? freshness.split("to") : [];
    const updateDates = () => {
        project.search_freshness = `${startDate.value}to${endDate.value}`;
        save();
    };
    field(dates, "搜索开始日期", start, updateDates);
    const startDate = dates.lastElementChild.querySelector("input");
    field(dates, "搜索结束日期", end, updateDates);
    const endDate = dates.lastElementChild.querySelector("input");
    startDate.type = endDate.type = "date";
    timeSelect.addEventListener("change", () => {
        dates.hidden = timeSelect.value !== "custom";
        if (!dates.hidden) updateDates();
        else {
            project.search_freshness = timeSelect.value;
            save();
        }
    });
    searchEditor.append(dates);
    const platforms = document.createElement("fieldset");
    const legend = document.createElement("legend");
    legend.textContent = "搜索平台（未选且未填网站域名时搜索内置平台）";
    platforms.append(legend);
    for (const [key, name] of Object.entries(searchPlatforms)) {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.style.width = "auto";
        input.checked = (project.search_platforms ?? []).includes(key);
        input.addEventListener("change", () => {
            const selected = new Set(project.search_platforms ?? []);
            if (input.checked) selected.add(key);
            else selected.delete(key);
            project.search_platforms = [...selected];
            save();
        });
        label.append(input, name);
        platforms.append(label);
    }
    searchEditor.append(platforms);
    field(searchEditor, "其他网站域名（例如 dongchedi.com）", (project.search_domains ?? []).join(", "), value => {
        project.search_domains = value.toLowerCase().split(/[\s,，]+/).filter(Boolean);
    });
    for (const [key, spec] of Object.entries(project.directions)) {
        const group = document.createElement("fieldset");
        const title = document.createElement("legend");
        title.textContent = `评价方向 · ${key}`;
        group.append(title);
        field(group, "方向名称", spec.name, value => spec.name = value);
        field(group, "方向说明", spec.description, value => spec.description = value);
        field(group, "评价对象", spec.target, value => spec.target = value);
        field(group, "路由规则（每行一条）", (spec.routing_criteria ?? []).join("\n"),
              value => spec.routing_criteria = lines(value), true);
        field(group, "评论方向规则（每行一条）", (spec.comment_routing_criteria ?? []).join("\n"),
              value => spec.comment_routing_criteria = lines(value), true);
        field(group, "评价规则（每行一条）", (spec.criteria ?? []).join("\n"), value => spec.criteria = lines(value), true);
        for (const [name, definition] of Object.entries(spec.tags)) {
            const row = document.createElement("div");
            row.className = "entry";
            let tag = name;
            field(row, "标签名称", name, value => {
                const next = value.trim();
                if (!next || next === tag || Object.hasOwn(spec.tags, next)) return;
                Object.defineProperty(spec.tags, next, {value: spec.tags[tag], writable: true, configurable: true, enumerable: true});
                delete spec.tags[tag];
                tag = next;
            });
            row.querySelector("input").addEventListener("change", event => { event.target.value = tag; });
            field(row, "标签定义", definition, value => spec.tags[tag] = value);
            button(row, "移除标签", () => delete spec.tags[tag]);
            group.append(row);
        }
        button(group, "添加标签", () => { spec.tags[nextKey(spec.tags, "新标签")] = ""; });
        button(group, "移除方向", () => delete project.directions[key]);
        editor.append(group);
    }
    button(editor, "添加方向", () => {
        project.directions[nextKey(project.directions, "direction_")] = {name: "", description: "", target: "", tags: {}};
    });
    const available = Object.entries(directionPresets).filter(([key]) => !Object.hasOwn(project.directions, key));
    if (available.length) {
        const label = document.createElement("label");
        label.textContent = "方向预设";
        const select = document.createElement("select");
        select.id = "direction-preset";
        label.htmlFor = select.id;
        for (const [key, spec] of available) select.add(new Option(spec.name, key));
        editor.append(label, select);
        button(editor, "加入方向预设", () => {
            const key = select.value;
            Object.defineProperty(project.directions, key, {
                value: structuredClone(directionPresets[key]), enumerable: true, configurable: true, writable: true,
            });
        });
    }
    const sources = document.createElement("div");
    sources.className = "source-list";
    const title = document.createElement("h3");
    title.textContent = `已选来源 · ${project.sources.length}`;
    sources.append(title);
    project.sources.forEach((source, index) => {
        const row = document.createElement("div");
        row.className = "source-row";
        field(row, "帖子链接", source.url, value => {
            if (source.url !== value) delete source.discovery;
            source.url = value;
        });
        field(row, "标题", source.title, value => source.title = value);
        button(row, "移除", () => project.sources.splice(index, 1));
        sources.append(row);
    });
    button(sources, "添加来源", () => project.sources.push({url: "", title: ""}));
    sourceEditor.append(sources);
}

advanced.addEventListener("toggle", () => {
    editor.hidden = advanced.open;
    sourceEditor.hidden = advanced.open;
    searchEditor.hidden = advanced.open;
    if (!advanced.open) {
        const previous = project;
        try {
            const parsed = JSON.parse(plan.value);
            if (!parsed?.directions || !Array.isArray(parsed.sources)) throw new Error();
            project = parsed;
            render();
            jsonError.hidden = true;
        } catch {
            project = previous;
            jsonError.textContent = "无法载入表单，请检查 JSON 的方向、标签和来源结构。";
            jsonError.hidden = false;
            advanced.open = true;
        }
    }
});
try {
    render();
} catch {
    advanced.open = true;
    editor.hidden = true;
    jsonError.textContent = "配置结构有误，请检查 JSON 后再载入表单。";
    jsonError.hidden = false;
}

const candidateData = document.querySelector("#candidate-data");
if (candidateData) {
    const candidates = JSON.parse(candidateData.textContent);
    for (const node of document.querySelectorAll("[data-candidate]")) {
        const {url, title, queries, reason} = candidates[Number(node.dataset.candidate)];
        node.addEventListener("click", () => {
            if (advanced.open) {
                try {
                    const updated = JSON.parse(plan.value);
                    if (!updated?.directions || !Array.isArray(updated.sources)) return;
                    project = updated;
                } catch {
                    return;
                }
            }
            if (!project.sources.some(source => source.url === url)) {
                const source = {url, title};
                if (queries?.length) source.discovery = {queries, reason};
                project.sources.push(source);
                save();
                render();
                editor.hidden = false;
                advanced.open = false;
            }
            node.textContent = "已加入来源";
        });
    }
}
