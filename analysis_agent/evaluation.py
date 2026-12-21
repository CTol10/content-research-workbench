import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

import config
from analysis_agent.pipeline import ANALYSIS_PIPELINE_VERSION, EMPTY_LABEL, AnalysisAgent
from analysis_agent.report import current_posts
from analysis_agent.settings import (
    EVALUATION_LABELS,
    UNKNOWN,
    post_key,
    post_keys,
    schema_version,
    source_aliases,
    source_url,
    validate_label,
)


def f1(expected, predicted):
    return 2 * len(expected & predicted) / (len(expected) + len(predicted)) if expected or predicted else 1.0


def label_metrics(comments, directions):
    expected_counts, predicted_counts, matches, sentiment_matches = (Counter() for _ in range(4))
    for comment in comments:
        expected = {
            (comment["expected_direction"], tag): sentiment for tag, sentiment in comment["expected"]["tags"].items()
        }
        predicted = {
            (comment["predicted_direction"], tag): sentiment for tag, sentiment in comment["prediction"]["tags"].items()
        }
        shared = {
            (comment["expected_direction"], tag)
            for tag in comment["expected"]["tags"].keys() - set(comment["missing_tags"])
        }
        expected_counts.update(expected.keys())
        predicted_counts.update(predicted.keys())
        matches.update(shared)
        sentiment_matches.update(key for key in shared if expected[key] == predicted[key])
    results = {}
    for direction, spec in directions.items():
        results[direction] = {}
        for tag in spec["tags"]:
            key = (direction, tag)
            total = expected_counts[key] + predicted_counts[key]
            results[direction][tag] = {
                "expected": expected_counts[key],
                "predicted": predicted_counts[key],
                "missed": expected_counts[key] - matches[key],
                "extra": predicted_counts[key] - matches[key],
                "sentiment_errors": matches[key] - sentiment_matches[key],
                "f1": 2 * matches[key] / total if total else None,
                "sentiment_f1": 2 * sentiment_matches[key] / total if total else None,
            }
    return results


def load_dataset(agent, path):
    return validate_dataset(agent, json.loads(Path(path).read_text(encoding="utf-8-sig")))


def merge_annotation_datasets(agent, datasets):
    posts = {}
    for data in datasets:
        for item in validate_dataset(agent, data):
            url = item["post"]["url"]
            metadata = {key: value for key, value in item.items() if key != "comments"}
            previous, comments = posts.setdefault(url, (metadata, {}))
            if metadata != previous:
                raise ValueError(f"同帖文件的正文、口播或帖子标注不同：{url}")
            for comment in item["comments"]:
                if comments.setdefault(comment["text"], comment) != comment:
                    raise ValueError(f"同帖文件的评论标注冲突：{url}")
    return validate_dataset(
        agent, [{**metadata, "comments": list(comments.values())} for metadata, comments in posts.values()]
    )


def validate_dataset(agent, data, *, directions=None):
    directions = agent.directions if directions is None else directions
    if not isinstance(data, list) or not data:
        raise ValueError("评测集必须包含至少一个帖子")
    keys = {}
    normalized = []
    aliases = agent.store.resolved_source_aliases()
    for number, item in enumerate(data, 1):
        location = f"第 {number} 个帖子"
        if not isinstance(item, dict) or not isinstance(item.get("post"), dict):
            raise ValueError(f"{location}必须包含帖子对象")
        post = item["post"]
        url = source_url(post)
        if not isinstance(url, str) or not url.strip():
            raise ValueError(f"{location}必须有唯一 URL 或有效的内部帖子 id")
        if item.get("template_placeholder") is True or url.startswith("fixture:replace-"):
            raise ValueError(f"{location}仍是模板示例。请替换示例内容后移除 template_placeholder 字段")
        location += f"（{url[:200]}）"
        for field in ("annotation_configuration", "export_configuration"):
            if field in item and (not isinstance(item[field], str) or not re.fullmatch(r"[0-9a-f]{64}", item[field])):
                raise ValueError(f"{location}的 {field} 必须是有效的配置指纹")
        if "resolved_url" in post and not isinstance(post["resolved_url"], str):
            raise ValueError(f"{location}的 resolved_url 必须是文本")
        if not isinstance(post.get("comment_warning", ""), str):
            raise ValueError(f"{location}的 comment_warning 必须是文本")
        if not isinstance(post.get("transcription_incomplete", False), bool):
            raise ValueError(f"{location}的 transcription_incomplete 必须为 true 或 false")
        redundant_id = isinstance(post.get("id"), str) and source_url({"id": post["id"]}) == url
        if url != post.get("url") or redundant_id:
            post = {**post, "url": url}
            if redundant_id:
                del post["id"]
            item = {**item, "post": post}
        try:
            identities = evaluation_post_keys(post, aliases)
        except ValueError as error:
            raise ValueError(f"{location}的 URL 格式无效") from error
        duplicates = [keys[key] for key in identities if key in keys]
        if duplicates:
            raise ValueError(f"{location}与第 {min(duplicates)} 个帖子重复，评测帖子必须有唯一 URL")
        keys.update(dict.fromkeys(identities, number))
        if any(
            post.get(field) is not None and not isinstance(post[field], str) for field in ("title", "body", "narration")
        ):
            raise ValueError(f"{location}的标题、正文和口播必须是文本")
        direction = item.get("direction")
        if item.get("direction_source") == "model":
            raise ValueError(f"请核对帖子方向并删除 direction_source 草稿标记：{url}")
        if not isinstance(direction, str) or (direction != UNKNOWN and direction not in directions):
            raise ValueError(f"{location}的评测方向未配置 {direction}")
        if not isinstance(item.get("comments"), list) or not item["comments"]:
            raise ValueError(f"{location}必须包含评论")
        targets = item.get("targets")
        if targets is not None and (
            not isinstance(targets, list)
            or not targets
            or any(not isinstance(target, str) or not target.strip() for target in targets)
        ):
            raise ValueError(f"{location}的 targets 必须包含至少一个有效的评价对象或别名")
        for index, comment in enumerate(item["comments"], 1):
            comment_location = f"{location}第 {index} 条评论"
            if not isinstance(comment, dict) or not isinstance(comment.get("text"), str) or not comment["text"].strip():
                raise ValueError(f"{comment_location}不能为空")
            comment_direction = comment.get("direction", direction)
            if not isinstance(comment_direction, str) or (
                comment_direction != UNKNOWN and comment_direction not in directions
            ):
                raise ValueError(f"{comment_location}的评测方向未配置 {comment_direction}")
            if comment_direction == UNKNOWN and comment.get("label") != EMPTY_LABEL:
                raise ValueError(f"{comment_location}为 unknown 时必须使用空标签")
            if comment_direction != UNKNOWN:
                try:
                    validate_label(comment.get("label"), directions[comment_direction])
                except ValueError as error:
                    raise ValueError(f"{comment_location}的标注无效。{error}") from error
            if "target" in comment and not isinstance(comment["target"], str):
                raise ValueError(f"{comment_location}的 target 必须是文本")
        normalized.append(item)
    return normalized


def evaluation_post_keys(post, aliases):
    keys = post_keys(post)
    return keys | {post_key(url) for url in resolved_alias_urls(keys, aliases)}


def resolved_alias_urls(keys, aliases):
    visited = set(keys)
    pending = list(visited)
    resolved = set()
    while pending:
        target = aliases.get(pending.pop())
        if target:
            resolved.add(target)
            key = post_key(target)
            if key not in visited:
                visited.add(key)
                pending.append(key)
    return resolved


def dataset_counts(data, directions):
    posts = Counter(item["direction"] for item in data)
    comments = Counter(comment.get("direction", item["direction"]) for item in data for comment in item["comments"])
    gaps = [
        {
            "url": post["url"],
            "comment_warning": post.get("comment_warning", ""),
            "transcription_incomplete": post.get("transcription_incomplete", False),
        }
        for item in data
        if (post := item["post"]).get("comment_warning") or post.get("transcription_incomplete")
    ]
    return {
        "posts": len(data),
        "comments": sum(len(item["comments"]) for item in data),
        "collection_gaps": gaps,
        "review_export_urls": [item["post"]["url"] for item in data if item.get("export_configuration")],
        "post_targets": sum(bool(item.get("targets")) for item in data),
        "comment_targets": sum("target" in comment for item in data for comment in item["comments"]),
        "directions": {
            key: {"posts": posts[key], "comments": comments[key]}
            for key in sorted(set(directions) | posts.keys() | comments.keys())
        },
    }


def dataset_preflight_summary(agent, data, *, project=None):
    supplied = source_aliases(item["post"] for item in data)
    saved = agent.store.resolved_source_aliases()
    aliases = {**supplied, **saved}
    alternate = {**saved, **supplied}

    def known_keys(post):
        return evaluation_post_keys(post, aliases) | evaluation_post_keys(post, alternate)

    feedback_keys = {key for source in agent.store.feedback_sources() for key in known_keys(source)}
    overlap = [item["post"]["url"] for item in data if known_keys(item["post"]) & feedback_keys]
    directions = agent.directions if project is None else project["directions"]
    rule_urls = agent.rule_source_urls if project is None else project.get("rule_source_urls", [])
    different_annotations = [
        item["post"]["url"]
        for item in data
        if item.get("annotation_configuration") and item["annotation_configuration"] != agent.configuration
    ]
    return {
        **dataset_counts(data, directions),
        "previously_reviewed_urls": overlap,
        "annotation_configuration_mismatch_urls": different_annotations,
        "rule_source_overlap_urls": list(
            dict.fromkeys(
                rule_source_overlap(agent, data, aliases, rule_urls=rule_urls)
                + rule_source_overlap(agent, data, alternate, rule_urls=rule_urls)
            )
        ),
    }


def repeated_comment_urls(development, holdout):
    def normalized(text):
        return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()

    texts = {normalized(comment["text"]) for item in development for comment in item["comments"]}
    return [
        item["post"]["url"]
        for item in holdout
        if any(normalized(comment["text"]) in texts for comment in item["comments"])
    ]


def rule_source_overlap(agent, data, aliases, *, rule_urls=None):
    urls = agent.rule_source_urls if rule_urls is None else rule_urls
    keys = {key for url in urls for key in evaluation_post_keys({"url": url}, aliases)}
    return [item["post"]["url"] for item in data if evaluation_post_keys(item["post"], aliases) & keys]


def evaluate(agent, path, *, use_memory=True, include_post_context=True, include_title=True):
    return evaluate_dataset(
        agent,
        load_dataset(agent, path),
        use_memory=use_memory,
        include_post_context=include_post_context,
        include_title=include_title,
    )


def validate_score_inputs(data, weights):
    annotated = {
        "target_accuracy": any(item.get("targets") for item in data),
        "comment_target_accuracy": any("target" in comment for item in data for comment in item["comments"]),
    }
    missing = [EVALUATION_LABELS[key] for key, present in annotated.items() if key in weights and not present]
    if missing:
        raise ValueError(f"评测集缺少加权指标所需的人工标注：{'、'.join(missing)}")


def evaluate_dataset(agent, data, *, use_memory=True, include_post_context=True, include_title=True, weights=None):
    weights = agent.evaluation_weights if weights is None else weights
    validate_score_inputs(data, weights)
    excluded_urls = {url for item in data for url in (item["post"]["url"], item["post"].get("resolved_url")) if url}
    supplied_aliases = source_aliases(item["post"] for item in data)
    saved_aliases = agent.store.resolved_source_aliases() if use_memory or agent.rule_source_urls else {}
    aliases = {**supplied_aliases, **saved_aliases}
    alternate_aliases = {**saved_aliases, **supplied_aliases}
    original_keys = {post_key(url) for url in excluded_urls}
    excluded_urls.update(
        resolved_alias_urls(original_keys, aliases) | resolved_alias_urls(original_keys, alternate_aliases)
    )
    excluded_keys = {post_key(url) for url in excluded_urls}
    memory_before = (
        agent.store.memory_fingerprint(agent.schemas, agent.configuration, excluded_keys=excluded_keys)
        if use_memory
        else None
    )

    details = []
    for item in data:
        direction = item["direction"]
        post = item["post"]
        if not include_post_context:
            post = {**post, "body": "", "narration": ""}
        if not include_title:
            post = {**post, "title": ""}
        run = agent.analyze_post(
            post,
            [c["text"] for c in item["comments"]],
            persist=False,
            excluded_urls=excluded_urls,
            use_memory=use_memory,
        )
        route_error = run["error"] == "方向路由失败"
        correct_route = not route_error and run["direction"] == direction
        samples = []
        for number, (expected, predicted) in enumerate(zip(item["comments"], run["records"], strict=True), 1):
            gold = expected["label"]
            actual = predicted["prediction"]
            expected_direction = expected.get("direction", direction)
            predicted_direction = predicted.get("direction", run["direction"])
            correct_comment_direction = (
                not route_error
                and predicted_direction == expected_direction
                and not (expected_direction == UNKNOWN and predicted["error"])
            )
            valid = correct_comment_direction and not predicted["error"]
            expected_target = expected.get("target")
            predicted_target = predicted.get("target", "")
            shared_tags = gold["tags"].keys() & actual["tags"].keys() if valid else set()
            samples.append(
                {
                    "number": number,
                    "text": expected["text"],
                    "expected": gold,
                    "prediction": actual,
                    "expected_direction": expected_direction,
                    "predicted_direction": predicted_direction,
                    "direction_match": correct_comment_direction,
                    "route_error": route_error,
                    "error": predicted["error"],
                    "model_evidence": predicted.get("evidence", {}),
                    "source_excerpts": predicted.get("source_excerpts"),
                    "memory_examples": predicted.get("memory_examples", []),
                    "expected_target": expected_target,
                    "predicted_target": predicted_target,
                    "target_match": None
                    if expected_target is None
                    else valid and (expected_target.strip().casefold() == predicted_target.strip().casefold()),
                    "missing_tags": sorted(gold["tags"].keys() - shared_tags),
                    "extra_tags": sorted(actual["tags"].keys() - shared_tags),
                    "sentiment_errors": {
                        tag: {"expected": gold["tags"][tag], "prediction": actual["tags"][tag]}
                        for tag in sorted(shared_tags)
                        if gold["tags"][tag] != actual["tags"][tag]
                    },
                    "tag_f1": f1(set(gold["tags"]), set(actual["tags"])) if valid else 0.0,
                    "tag_sentiment_f1": f1(set(gold["tags"].items()), set(actual["tags"].items())) if valid else 0.0,
                    "comparison_accuracy": float(
                        valid and gold.get("has_comparison", "否") == actual["has_comparison"]
                    ),
                    "exact_match": valid
                    and gold["tags"] == actual["tags"]
                    and gold.get("has_comparison", "否") == actual["has_comparison"]
                    and (
                        expected_target is None
                        or expected_target.strip().casefold() == predicted_target.strip().casefold()
                    ),
                }
            )
        target = run["context"]["target"]
        targets = item.get("targets")
        details.append(
            {
                "url": item["post"]["url"],
                "direction": direction,
                "predicted_direction": run["direction"],
                "predicted_target": target,
                "expected_targets": targets,
                "target_match": None
                if targets is None
                else correct_route and any(target.strip().casefold() == alias.strip().casefold() for alias in targets),
                "context_summary": run["context"]["summary"],
                "direction_accuracy": float(correct_route),
                "route_error": route_error,
                "post_direction_pending": run["error"] == "方向待确认",
                "comments": samples,
                **{
                    key: sum(sample[key] for sample in samples) / len(samples)
                    for key in ("tag_f1", "tag_sentiment_f1", "comparison_accuracy")
                },
            }
        )
    keys = ("direction_accuracy", "tag_f1", "tag_sentiment_f1", "comparison_accuracy")
    by_direction = {
        direction: {
            key: sum(row[key] for row in details if row["direction"] == direction)
            / sum(row["direction"] == direction for row in details)
            for key in keys
        }
        for direction in sorted({row["direction"] for row in details})
    }
    metrics = {key: sum(row[key] for row in by_direction.values()) / len(by_direction) for key in keys}
    all_comments = [comment for post in details for comment in post["comments"]]
    comment_direction_totals = Counter(comment["expected_direction"] for comment in all_comments)
    comment_direction_hits = Counter(
        comment["expected_direction"] for comment in all_comments if comment["direction_match"]
    )
    comment_routes = {key: {"predicted": {}, "pending": 0, "failed": 0} for key in comment_direction_totals}
    for comment in all_comments:
        routes = comment_routes[comment["expected_direction"]]
        predicted = comment["predicted_direction"]
        if comment["error"] == "方向待确认":
            routes["pending"] += 1
        elif comment["route_error"] or (predicted == UNKNOWN and comment["error"]):
            routes["failed"] += 1
        else:
            routes["predicted"][predicted] = routes["predicted"].get(predicted, 0) + 1
    run_counts = {
        "posts": len(details),
        "comments": len(all_comments),
        "post_route_failures": sum(post["route_error"] for post in details),
        "comments_skipped_by_route_failure": sum(len(post["comments"]) for post in details if post["route_error"]),
        "comment_analysis_failures": sum(
            bool(comment["error"]) and comment["error"] != "方向待确认"
            for post in details
            if not post["route_error"]
            for comment in post["comments"]
        ),
        "post_directions_pending": sum(post["post_direction_pending"] for post in details),
    }
    metrics["comment_direction_accuracy"] = sum(comment["direction_match"] for comment in all_comments) / len(
        all_comments
    )
    scope_counts = Counter()
    for comment in all_comments:
        expected_outside = comment["expected_direction"] == UNKNOWN
        if comment["error"]:
            scope_counts["pending" if comment["error"] == "方向待确认" else "analysis_failures"] += 1
        elif comment["predicted_direction"] == UNKNOWN:
            scope_counts["correctly_excluded" if expected_outside else "wrongly_excluded"] += 1
            scope_counts["excluded_with_quote"] += bool(comment["model_evidence"].get("范围外依据"))
        elif expected_outside:
            scope_counts["missed_outside"] += 1
    target_matches = [post["target_match"] for post in details if post["target_match"] is not None]
    metrics["target_accuracy"] = sum(target_matches) / len(target_matches) if target_matches else None
    comment_targets = [
        comment["target_match"]
        for post in details
        for comment in post["comments"]
        if comment["target_match"] is not None
    ]
    metrics["comment_target_accuracy"] = sum(comment_targets) / len(comment_targets) if comment_targets else None
    predicted_tags = sum(len(comment["prediction"]["tags"]) for post in details for comment in post["comments"])
    cited_tags = sum(
        len(comment["prediction"]["tags"].keys() & comment["model_evidence"].keys()) for comment in all_comments
    )
    metrics["evidence_coverage"] = cited_tags / predicted_tags if predicted_tags else None
    total_weight = sum(weights.values())
    score = sum((weight / total_weight) * metrics[key] for key, weight in weights.items())
    memory_after = (
        agent.store.memory_fingerprint(agent.schemas, agent.configuration, excluded_keys=excluded_keys)
        if use_memory
        else None
    )
    return {
        "score": round(100 * score, 2),
        "sample_counts": dataset_counts(data, agent.directions),
        "annotation_configurations": dict(
            Counter(
                item["annotation_configuration"]
                for item in data
                if isinstance(item.get("annotation_configuration"), str) and item["annotation_configuration"]
            )
        ),
        "rule_source_overlap_urls": list(
            dict.fromkeys(
                rule_source_overlap(agent, data, aliases) + rule_source_overlap(agent, data, alternate_aliases)
            )
        ),
        "rule_source_urls": list(agent.rule_source_urls),
        "by_label": label_metrics(all_comments, agent.directions),
        "provenance": {
            "dataset": schema_version(data),
            "configuration": agent.configuration,
            "pipeline_version": ANALYSIS_PIPELINE_VERSION,
            "model": config.MIMO_MODEL,
            "embedding": agent.embed.version,
            "memory_before": memory_before,
            "memory_after": memory_after,
        },
        "analysis_definition": {"objective": agent.objective, "directions": agent.directions},
        "run_counts": run_counts,
        "scope_counts": {
            key: scope_counts[key]
            for key in (
                "correctly_excluded",
                "wrongly_excluded",
                "missed_outside",
                "pending",
                "analysis_failures",
                "excluded_with_quote",
            )
        },
        "score_weights": weights,
        "comment_direction_accuracy_by_direction": {
            key: comment_direction_hits[key] / count for key, count in comment_direction_totals.items()
        },
        "comment_direction_routes": comment_routes,
        "target_annotation_counts": {
            "target_accuracy": len(target_matches),
            "comment_target_accuracy": len(comment_targets),
        },
        "metrics": metrics,
        "by_direction": by_direction,
        "posts": details,
        "inputs": {"post_context": include_post_context, "title": include_title, "memory": use_memory},
    }


def compare_project(agent, data, project):
    data = validate_dataset(agent, data)
    validate_dataset(agent, data, directions=project["directions"])
    validate_score_inputs(data, agent.evaluation_weights)
    candidate = AnalysisAgent(store=agent.store, project=project, complete=agent.complete, embed=agent.embed)
    return compare_results(
        evaluate_dataset(agent, data, use_memory=False),
        evaluate_dataset(candidate, data, use_memory=False, weights=agent.evaluation_weights),
    )


def export_annotation_draft(agent, snapshot_ids):
    selected = set(snapshot_ids)
    drafts = []
    for key, source, records in current_posts(agent):
        if key not in selected:
            continue
        post = {
            field: source[field]
            for field in ("url", "resolved_url", "title", "body", "narration", "platform")
            if field in source
        }
        for field in ("comment_warning", "transcription_incomplete"):
            if source.get(field):
                post[field] = source[field]
        comments = [
            {"text": text, "label": None}
            for text in dict.fromkeys(record["text"] for record, _, _ in records)
            if text.strip()
        ]
        if comments:
            drafts.append({"post": post, "direction": source.get("confirmed_direction"), "comments": comments})
    return drafts if len(drafts) == len(selected) else []


def export_reviewed(agent):
    posts = []
    for _, source, records in current_posts(agent):
        reviewed = [(record, correction) for record, _, correction in records if correction and record["text"].strip()]
        if not reviewed:
            continue
        post = {name: source[name] for name in ("url", "title", "body", "narration", "platform") if name in source}
        if source.get("resolved_url"):
            post["resolved_url"] = source["resolved_url"]
        for field in ("comment_warning", "transcription_incomplete"):
            if source.get(field):
                post[field] = source[field]
        directions = {correction["direction"] for _, correction in reviewed}
        confirmed = source.get("confirmed_direction")
        direction = confirmed or source["direction"]
        comments = {}
        for record, correction in reviewed:
            text = record["text"]
            comment = {"text": text, "label": correction["label"]}
            if len(directions) > 1 or correction["direction"] != direction:
                comment["direction"] = correction["direction"]
            if "target" in correction:
                comment["target"] = correction["target"]
            if comments.setdefault(text, comment) != comment:
                raise ValueError(f"同一帖子的重复评论标注冲突，请统一后再导出：{source['url']}")
        entry = {
            "post": post,
            "direction": direction,
            "comments": list(comments.values()),
            "export_configuration": agent.configuration,
        }
        if not confirmed and directions != {direction}:
            entry["direction_source"] = "model"
        posts.append(entry)
    return posts


def compare_results(baseline, candidate):
    before_dataset = baseline.get("provenance", {}).get("dataset")
    after_dataset = candidate.get("provenance", {}).get("dataset")
    if before_dataset and after_dataset and before_dataset != after_dataset:
        raise ValueError("比较报告必须使用同一份评测数据，包括标题、正文和口播")
    if baseline.get("score_weights") != candidate.get("score_weights"):
        raise ValueError("比较报告必须使用相同的评测权重")
    improved, regressed, metric_changes_by_comment, analysis_failures = [], [], [], []
    post_direction_changes = []
    for before, after in zip(baseline["posts"], candidate["posts"], strict=True):
        if (before["url"], before["direction"], before["expected_targets"]) != (
            after["url"],
            after["direction"],
            after["expected_targets"],
        ):
            raise ValueError("比较报告必须使用同一评测集")
        route_fields = ("predicted_direction", "post_direction_pending", "route_error", "direction_accuracy")
        if any(before.get(key) != after.get(key) for key in route_fields):
            post_direction_changes.append(
                {
                    "url": after["url"],
                    "expected_direction": after["direction"],
                    "before": {key: before.get(key) for key in route_fields},
                    "after": {key: after.get(key) for key in route_fields},
                }
            )
        for previous, current in zip(before["comments"], after["comments"], strict=True):
            if (
                previous["text"],
                previous["expected"],
                previous["expected_target"],
                previous.get("expected_direction"),
            ) != (current["text"], current["expected"], current["expected_target"], current.get("expected_direction")):
                raise ValueError("比较报告必须使用相同的评论与人工标注")
            item = {
                "url": after["url"],
                "number": current["number"],
                "text": current["text"],
                "expected": current["expected"],
                "before": previous["prediction"],
                "after": current["prediction"],
                "expected_direction": current.get("expected_direction", after["direction"]),
                "before_direction": previous.get("predicted_direction", before["predicted_direction"]),
                "after_direction": current.get("predicted_direction", after["predicted_direction"]),
                "before_error": previous["error"],
                "after_error": current["error"],
                "before_source_excerpts": previous.get("source_excerpts"),
                "after_source_excerpts": current.get("source_excerpts"),
                "before_memory_examples": previous.get("memory_examples", []),
                "after_memory_examples": current.get("memory_examples", []),
                "before_label_errors": {
                    key: previous.get(key) for key in ("missing_tags", "extra_tags", "sentiment_errors")
                },
                "after_label_errors": {
                    key: current.get(key) for key in ("missing_tags", "extra_tags", "sentiment_errors")
                },
                "expected_target": current["expected_target"],
                "before_target": previous["predicted_target"],
                "after_target": current["predicted_target"],
            }
            metrics = {
                key: round(current[key] - previous[key], 6)
                for key in ("tag_f1", "tag_sentiment_f1", "comparison_accuracy")
                if current[key] != previous[key]
            }
            if previous["target_match"] != current["target_match"]:
                metrics["target_match"] = int(current["target_match"]) - int(previous["target_match"])
            if previous.get("direction_match") != current.get("direction_match"):
                metrics["comment_direction_accuracy"] = int(current["direction_match"]) - int(
                    previous["direction_match"]
                )
            if metrics or any(
                item[f"before{suffix}"] != item[f"after{suffix}"] for suffix in ("", "_direction", "_target", "_error")
            ):
                metric_changes_by_comment.append({**item, "metric_changes": metrics})
            if any(
                row.get("route_error") or (row["error"] and row["error"] != "方向待确认") for row in (previous, current)
            ):
                analysis_failures.append(item)
            elif previous["exact_match"] != current["exact_match"]:
                changes = improved if current["exact_match"] else regressed
                changes.append(item)
    known_rule_sources = set(baseline.get("rule_source_overlap_urls", [])) | set(
        candidate.get("rule_source_overlap_urls", [])
    )
    return {
        "baseline": baseline,
        "candidate": candidate,
        "improved": improved,
        "regressed": regressed,
        "analysis_failures": analysis_failures,
        "post_direction_changes": post_direction_changes,
        "rule_source_overlap_urls": [post["url"] for post in candidate["posts"] if post["url"] in known_rule_sources],
        "comment_metric_changes": metric_changes_by_comment,
        "score_change": round(candidate["score"] - baseline["score"], 2),
        "metric_changes": {
            key: round(value - baseline["metrics"][key], 6)
            for key, value in candidate["metrics"].items()
            if value is not None and baseline["metrics"].get(key) is not None
        },
    }
