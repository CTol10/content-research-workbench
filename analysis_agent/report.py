from collections import Counter, defaultdict

from analysis_agent.settings import SENTIMENTS, UNKNOWN, post_key, post_keys, source_aliases, validate_label


def comment_key(key, post, text):
    return key, tuple(post.get(field) or "" for field in ("title", "body", "narration")), text


def current_posts(agent, *, snapshots=None):
    snapshots = agent.store.analysis_snapshots() if snapshots is None else snapshots
    aliases = source_aliases(snapshot["post"] for snapshot in snapshots)
    source_keys = (
        None
        if agent.project_sources is None
        else {post_key(aliases[key]) if key in aliases else key for key in agent.project_sources}
    )
    latest = {}
    prior_reviews = {}
    for snapshot in snapshots:
        post = snapshot["post"]
        original = post_key(post["url"])
        key = post_key(aliases[original]) if original in aliases else original
        if source_keys is not None and key not in source_keys:
            continue
        version = post.get("configuration")
        if version is None or version == agent.configuration:
            latest.setdefault(key, snapshot)
        text_counts = Counter(record["text"] for record in snapshot["comments"])
        for record in snapshot["comments"]:
            correction = record["correction"]
            if (
                correction
                and text_counts[record["text"]] == 1
                and (correction["schema"] == agent.schemas.get(correction["direction"]))
            ):
                prior_reviews.setdefault(comment_key(key, post, record["text"]), record)

    for key, snapshot in latest.items():
        post = snapshot["post"]
        resolved = aliases.get(post_key(post["url"]))
        if resolved and not post.get("resolved_url"):
            post = {**post, "resolved_url": resolved}
        rows = []
        duplicates = Counter(record["text"] for record in snapshot["comments"])
        for record in snapshot["comments"]:
            correction = record["correction"]
            if correction and correction["schema"] != agent.schemas.get(correction["direction"]):
                correction = None
            review = record
            if correction is None and duplicates[record["text"]] == 1:
                previous = prior_reviews.get(comment_key(key, post, record["text"]))
                if previous and (
                    not post.get("confirmed_direction")
                    or post.get("original_direction") == post["confirmed_direction"]
                    or previous["correction"]["direction"] == post["confirmed_direction"]
                ):
                    review, correction = previous, previous["correction"]
            rows.append((record, review, correction))
        yield snapshot["id"], post, rows


def build_report(agent):
    from analysis_agent.pipeline import ANALYSIS_PIPELINE_VERSION

    totals = Counter(posts=0, comments=0, reviewed=0, model_only=0, unresolved=0, out_of_scope=0, diagnosis_pending=0)
    counts = defaultdict(Counter)
    feedback = defaultdict(Counter)
    counted_reviews = set()
    aspects = defaultdict(lambda: defaultdict(Counter))
    targets = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
    posts = []
    analyzed = set()
    incomplete = set()
    snapshots = agent.store.analysis_snapshots()
    aliases = source_aliases(snapshot["post"] for snapshot in snapshots)
    for snapshot_id, post, records in current_posts(agent, snapshots=snapshots):
        analyzed.update(post_keys(post))
        if post.get("comment_warning") or post.get("transcription_incomplete"):
            incomplete.update(post_keys(post))
        totals["posts"] += 1
        rows = []
        for record, review, correction in records:
            direction = correction["direction"] if correction else record["direction"]
            prediction = correction["label"] if correction else record["prediction"]
            diagnosis_pending = bool(correction and correction["learn"] and not review["diagnosed"])
            if correction and review["id"] not in counted_reviews:
                counted_reviews.add(review["id"])
                feedback_status = {0: "disabled", 1: "enabled"}.get(review["memory_enabled"])
                if diagnosis_pending:
                    feedback_status = "diagnosis_pending"
                if feedback_status:
                    feedback[direction][feedback_status] += 1
            spec = agent.review_directions.get(direction)
            try:
                label = validate_label(prediction, spec) if spec is not None else None
            except ValueError:
                label = None
            unresolved = label is None or (not correction and bool(record["error"]))
            status = "unresolved" if unresolved else "reviewed" if correction else "model_only"
            totals["comments"] += 1
            totals[status] += 1
            totals["out_of_scope"] += direction == UNKNOWN and not unresolved
            totals["diagnosis_pending"] += diagnosis_pending
            counts[direction][status] += 1
            model_target = record["target"] if record["target"] is not None else post["context"]["target"]
            target = (correction or {}).get("target", model_target) if direction != UNKNOWN else ""
            if not unresolved:
                for tag, sentiment in label["tags"].items():
                    aspects[direction][tag][sentiment] += 1
                    targets[direction][target][tag][sentiment] += 1
            rows.append(
                {
                    "id": review["id"],
                    "text": record["text"],
                    "direction": direction,
                    "status": status,
                    "prediction": record["prediction"],
                    "effective": None if unresolved else label,
                    "error": record["error"] if unresolved else "",
                    "diagnosis_pending": diagnosis_pending,
                    "target": target,
                    "model_target": model_target,
                    "model_evidence": record["evidence"],
                }
            )
        posts.append(
            {
                "id": snapshot_id,
                "url": post["url"],
                "title": post.get("title", ""),
                "platform": post.get("platform", ""),
                "model_direction": post["direction"],
                "context": post["context"],
                "pipeline_version": post.get("pipeline_version"),
                "confirmed_direction": post.get("confirmed_direction"),
                "analysis_error": post.get("analysis_error", ""),
                "comments": rows,
                "post_label_error": post.get("post_label_error", ""),
                "comment_warning": post.get("comment_warning", ""),
                "comments_confirmed_empty": post.get("comments_confirmed_empty", False),
                "transcription_incomplete": post.get("transcription_incomplete", False),
                "collected_comment_count": post.get("collected_comment_count"),
            }
        )

    directions = {
        key: {
            "name": agent.review_directions.get(key, {}).get("name", key),
            "comments": dict(counter),
            "tags": {
                tag: {sentiment: values[sentiment] for sentiment in SENTIMENTS} for tag, values in aspects[key].items()
            },
            "targets": {
                target: {
                    tag: {sentiment: values[sentiment] for sentiment in SENTIMENTS} for tag, values in tags.items()
                }
                for target, tags in targets[key].items()
            },
        }
        for key, counter in counts.items()
    }
    sources = agent.project_sources
    coverage = None
    if sources is not None:
        pending = [
            url
            for key, url in sources.items()
            if key not in analyzed and (key not in aliases or post_key(aliases[key]) not in analyzed)
        ]
        incomplete_urls = [
            url
            for key, url in sources.items()
            if key in incomplete or (key in aliases and post_key(aliases[key]) in incomplete)
        ]
        coverage = {
            "selected": len(sources),
            "analyzed": len(sources) - len(pending),
            "pending_urls": pending,
            "incomplete_urls": incomplete_urls,
        }
    return {
        "objective": agent.objective,
        "configuration": agent.configuration,
        "coverage": coverage,
        "direction_definitions": agent.directions,
        "classification_memory_counts": agent.store.classification_memory_counts(agent.schemas, agent.embed.version),
        "rule_source_urls": list(agent.rule_source_urls),
        "refinement_evaluation": agent.refinement_evaluation,
        "pipeline_version": ANALYSIS_PIPELINE_VERSION,
        "evaluation_weights": agent.evaluation_weights,
        "feedback_by_direction": {
            key: {status: values[status] for status in ("enabled", "disabled", "diagnosis_pending")}
            for key, values in feedback.items()
        },
        "totals": dict(totals),
        "directions": directions,
        "posts": posts,
    }
