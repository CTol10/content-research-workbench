from copy import deepcopy

from analysis_agent.context import CommentContext
from analysis_agent.evaluation import (
    compare_results,
    evaluate_dataset,
    evaluation_post_keys,
    load_dataset,
    repeated_comment_urls,
    rule_source_overlap,
    validate_score_inputs,
)
from analysis_agent.pipeline import SYSTEM, AnalysisAgent
from analysis_agent.settings import DEFAULT_EVALUATION_WEIGHTS, UNKNOWN, routing_spec, source_aliases


def new_rules(proposed, existing, direction):
    if (
        not isinstance(proposed, list)
        or len(proposed) > 3
        or any(not isinstance(rule, str) or not rule.strip() or len(rule.strip()) > 500 for rule in proposed)
    ):
        raise ValueError(f"方向 {direction} 的候选规则格式无效")
    return [rule for rule in dict.fromkeys(rule.strip() for rule in proposed) if rule not in existing]


def refine(agent, project, development_path, holdout_path):
    return refine_datasets(agent, project, load_dataset(agent, development_path), load_dataset(agent, holdout_path))


def validate_refinement_inputs(agent, development, holdout):
    saved_aliases = agent.store.resolved_source_aliases()
    supplied_aliases = source_aliases(item["post"] for item in (*development, *holdout))
    aliases = {**supplied_aliases, **saved_aliases}
    alternate_aliases = {**saved_aliases, **supplied_aliases}

    def identities(item):
        return evaluation_post_keys(item["post"], aliases) | evaluation_post_keys(item["post"], alternate_aliases)

    development_keys = {key for item in development for key in identities(item)}
    overlap = [item["post"]["url"] for item in holdout if identities(item) & development_keys]
    rule_overlap = list(
        dict.fromkeys(
            rule_source_overlap(agent, holdout, aliases) + rule_source_overlap(agent, holdout, alternate_aliases)
        )
    )
    errors = []
    if overlap:
        errors.append("开发集与留出集不能包含同一个帖子。请更换留出样本 " + "、".join(overlap))
    if rule_overlap:
        errors.append("留出集包含曾用于生成当前规则的帖子，请更换样本 " + "、".join(rule_overlap))
    if errors:
        raise ValueError("。".join(errors))
    validate_score_inputs(holdout, agent.evaluation_weights)


def refine_datasets(agent, project, development, holdout):
    validate_refinement_inputs(agent, development, holdout)
    diagnostics = evaluate_dataset(agent, development, use_memory=False, weights=DEFAULT_EVALUATION_WEIGHTS)
    errors = {}
    correct_examples = {}
    routing_errors = []
    post_routing_controls = {}
    comment_routing_errors = []
    comment_routing_controls = {}
    for item, prediction in zip(development, diagnostics["posts"], strict=True):
        direction = item["direction"]
        source = item["post"]
        if prediction["route_error"]:
            continue
        routing_match = prediction["predicted_direction"] == direction
        post_examples = post_routing_controls.setdefault(direction, []) if routing_match else routing_errors
        if len(post_examples) < (2 if routing_match else 6):
            post_examples.append(
                (
                    source,
                    {
                        "expected_direction": direction,
                        "predicted_direction": prediction["predicted_direction"],
                        "title": (source.get("title") or "")[:500],
                        "body": (source.get("body") or "")[:2000],
                        "narration": (source.get("narration") or "")[:2500],
                        "comments": [comment["text"][:400] for comment in item["comments"][:4]],
                    },
                )
            )
        context = CommentContext(source, agent.embed)
        for comment in prediction["comments"]:
            comment_direction = comment["expected_direction"]
            excerpts = comment["source_excerpts"]
            if comment["direction_match"] and not comment["error"]:
                controls = comment_routing_controls.setdefault(comment_direction, [])
                if len(controls) < 2:
                    controls.append(
                        (
                            source,
                            {
                                "expected_direction": comment_direction,
                                "post_direction": prediction["predicted_direction"],
                                "text": comment["text"][:1500],
                                **(excerpts or {}),
                            },
                        )
                    )
            if comment["exact_match"] and comment_direction in agent.directions:
                examples = correct_examples.setdefault(comment_direction, [])
                if len(examples) < 6:
                    examples.append(
                        (
                            source,
                            {
                                "text": comment["text"][:1500],
                                "expected": comment["expected"],
                                **(excerpts or context.for_comment(comment["text"], 2000, 2500)),
                            },
                        )
                    )
            has_configured_direction = (
                comment_direction in agent.directions or comment["predicted_direction"] in agent.directions
            )
            if (
                (prediction["predicted_direction"] == direction or comment_direction == UNKNOWN)
                and has_configured_direction
                and not comment["direction_match"]
                and comment["error"] in {"", "方向待确认"}
                and len(comment_routing_errors) < 6
            ):
                comment_routing_errors.append(
                    (
                        source,
                        {
                            "expected_direction": comment_direction,
                            "predicted_direction": comment["predicted_direction"],
                            "post_direction": prediction["predicted_direction"],
                            "model_evidence": comment["model_evidence"],
                            "analysis_error": comment["error"],
                            "expected_post_direction": direction,
                            "text": comment["text"][:1500],
                            **(excerpts or context.for_comment(comment["text"], 2000, 2500)),
                        },
                    )
                )
            if (
                comment_direction in agent.directions
                and comment["direction_match"]
                and not comment["exact_match"]
                and not comment["error"]
            ):
                examples = errors.setdefault(comment_direction, [])
                if len(examples) < 6:
                    examples.append(
                        (
                            source,
                            {
                                **{key: value for key, value in comment.items() if key != "source_excerpts"},
                                "text": comment["text"][:1500],
                                **(excerpts or context.for_comment(comment["text"], 2000, 2500)),
                            },
                        )
                    )
    if not errors and not routing_errors and not comment_routing_errors:
        raise ValueError("开发集中没有可用于修订规则的有效误判")

    candidate = deepcopy(project)
    changes = {}
    routing_changes = {}
    comment_routing_changes = {}
    rule_sources = []
    for field, batch, output, subject in (
        ("routing_criteria", routing_errors, routing_changes, "整帖"),
        ("comment_routing_criteria", comment_routing_errors, comment_routing_changes, "单条评论"),
    ):
        if not batch:
            continue
        sources, examples = zip(*batch, strict=False)
        relevant = {item[key] for item in examples for key in ("expected_direction", "predicted_direction")}
        control_pool = comment_routing_controls if field == "comment_routing_criteria" else post_routing_controls
        controls = [control for key in sorted(relevant) for control in control_pool.get(key, [])][:6]
        proposed = agent.complete(
            SYSTEM + f"根据开发集的{subject}方向误判提出可复用的路由规则，区分相近方向与范围外内容。"
            "只为现有且与误判相关的方向添加规则。不要记忆具体样本文案或专名。"
            "如提供 development_routing_controls，新规则应保留这些开发集样本已判对的方向。"
            '返回 {"routing_criteria":{"现有方向键":["规则"]}}，每个方向最多三条，'
            "无充分证据时返回空对象。可通过现有方向的排除条件把范围外内容路由到 unknown。",
            {
                "objective": agent.objective,
                "directions": {
                    key: {**routing_spec(value), field: value.get(field, [])} for key, value in agent.directions.items()
                },
                (
                    "development_routing_errors"
                    if field == "routing_criteria"
                    else "development_comment_routing_errors"
                ): examples,
                **({"development_routing_controls": [example for _, example in controls]} if controls else {}),
            },
        ).get("routing_criteria")
        if not isinstance(proposed, dict) or set(proposed) - (set(agent.directions) & relevant):
            raise ValueError("候选路由规则包含未配置或与误判无关的方向")
        for direction, rules in proposed.items():
            spec = candidate["directions"][direction]
            existing = spec.get(field, [])
            added = new_rules(rules, existing, direction)
            if added:
                output[direction] = added
                spec[field] = [*existing, *added]
        if output:
            rule_sources.extend(sources)
            rule_sources.extend(source for source, _ in controls)
    for direction, batch in errors.items():
        sources, examples = zip(*batch, strict=False)
        missing_tags = {tag for item in examples for tag in item["missing_tags"]}
        extra_tags = {tag for item in examples for tag in item["extra_tags"]}
        controls = [
            (source, example)
            for source, example in correct_examples.get(direction, [])
            if extra_tags.intersection(example["expected"]["tags"])
            and not missing_tags.intersection(example["expected"]["tags"])
        ]
        spec = candidate["directions"][direction]
        proposed = agent.complete(
            SYSTEM + "根据开发集误判提出可复用的评价边界。保留方向、标签与现有规则，"
            "只建议可被人工标注和来源支持的新规则。结合预测与标注逐项说明边界："
            "人工保留或补充的标签写明适用条件，人工移除的误加标签写明何时应排除，避免只补标签而保留误加项。"
            "extra_tags 是人工标注明确未选的标签。在同一适用条件下，不能建议把它与 missing_tags 并列标注。"
            "development_controls 是已经判对的开发集反例，新规则应保留这些样例的人工标签。"
            "当开发集误判与反例评价同一属性但标注不同，找出两者在评论表述或正文口播中的可观察区别。"
            "先在心里把候选规则分别应用到误判和反例；若无法复现两边的人工标签，放弃该规则。"
            "不要从单个样本推断普遍适用的精确数值阈值。不要记忆具体样本文案或专名。"
            '返回 {"criteria":["规则"]}，无充分证据时返回空数组，最多三条。',
            {
                "objective": agent.objective,
                "direction": spec,
                "development_errors": examples,
                "development_controls": [example for _, example in controls],
            },
        ).get("criteria")
        existing = spec.get("criteria", [])
        new = new_rules(proposed, existing, direction)
        if new:
            changes[direction] = new
            spec["criteria"] = [*existing, *new]
            rule_sources.extend(sources)
            rule_sources.extend(source for source, _ in controls)
    if not changes and not routing_changes and not comment_routing_changes:
        raise ValueError("没有生成可用的新增规则")

    candidate["rule_source_urls"] = list(
        dict.fromkeys(
            [
                *agent.rule_source_urls,
                *(url for source in rule_sources for url in (source["url"], source.get("resolved_url")) if url),
            ]
        )
    )
    candidate_agent = AnalysisAgent(store=agent.store, project=candidate, complete=agent.complete, embed=agent.embed)
    development_comparison = compare_results(
        diagnostics,
        evaluate_dataset(candidate_agent, development, use_memory=False, weights=DEFAULT_EVALUATION_WEIGHTS),
    )
    comparison = compare_results(
        evaluate_dataset(agent, holdout, use_memory=False),
        evaluate_dataset(candidate_agent, holdout, use_memory=False, weights=agent.evaluation_weights),
    )
    comparison["repeated_comment_urls"] = repeated_comment_urls(development, holdout)
    if any(
        comparison[version]["run_counts"][key]
        for version in ("baseline", "candidate")
        for key in ("post_route_failures", "comment_analysis_failures")
    ):
        raise ValueError("留出集存在模型请求或解析失败，请重试后比较")
    candidate["refinement_evaluation"] = {
        "model": comparison["candidate"]["provenance"]["model"],
        "embedding": comparison["candidate"]["provenance"]["embedding"],
        "pipeline_version": comparison["candidate"]["provenance"]["pipeline_version"],
        "dataset": comparison["candidate"]["provenance"]["dataset"],
        "baseline_configuration": agent.configuration,
        "candidate_configuration": candidate_agent.configuration,
        "baseline_score": comparison["baseline"]["score"],
        "candidate_score": comparison["candidate"]["score"],
        "score_weights": comparison["candidate"]["score_weights"],
    }
    return candidate, {
        "added_criteria": changes,
        "added_routing_criteria": routing_changes,
        "added_comment_routing_criteria": comment_routing_changes,
        "development": development_comparison,
        "holdout": comparison,
    }
