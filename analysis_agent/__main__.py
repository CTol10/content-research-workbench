import argparse
import sys
from pathlib import Path

from analysis_agent.pipeline import DEFAULT_DIRECTIONS, AnalysisAgent
from analysis_agent.settings import encode


def main():
    if sys.platform == "win32" and not sys.stdout.isatty() and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="评论分析 Agent 的人工复核与评测")
    parser.add_argument("--directions", default=DEFAULT_DIRECTIONS)
    parser.add_argument("--db")
    parser.add_argument("--project")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review")
    review.add_argument("--port", type=int, default=8765)
    evaluation = commands.add_parser("evaluate")
    evaluation.add_argument("dataset")
    compare = evaluation.add_mutually_exclusive_group()
    compare.add_argument("--compare-memory", action="store_true")
    compare.add_argument("--no-memory", action="store_true", help="保留帖子上下文，关闭人工纠偏记忆")
    compare.add_argument("--compare-context", action="store_true", help="比较有无正文和口播的分析结果")
    compare.add_argument("--compare-title", action="store_true", help="比较有无帖子标题的分析结果")
    compare.add_argument("--candidate", help="用相同评测集比较候选项目 JSON 的配置")
    preflight = commands.add_parser("validate-dataset", help="检查评测标注，无需调用模型")
    preflight.add_argument("dataset")
    preflight.add_argument("--holdout", help="同时检查留出集及两份数据的同帖重叠")
    refinement = commands.add_parser("refine", help="用开发集生成候选规则并用留出集复测")
    refinement.add_argument("development")
    refinement.add_argument("holdout")
    refinement.add_argument("output", help="新建候选项目 JSON，评测报告输出到终端")
    exporting = commands.add_parser("export-reviewed", help="把当前配置下的人工标注导出为评测集草稿")
    exporting.add_argument("output")
    commands.add_parser("report", help="输出合并人工结论的舆情结果 JSON")
    replay = commands.add_parser("reanalyze", help="用当前配置重分析数据库中的帖子")
    replay.add_argument("--resume", action="store_true")
    replay.add_argument("--no-memory", action="store_true")
    replay.add_argument("--limit", type=int)
    planning = commands.add_parser("plan")
    planning.add_argument("brief", help="UTF-8 舆情需求文本文件")
    planning.add_argument("output", help="待确认的任务 JSON")
    planning.add_argument("--standards", help="UTF-8 评价标准文本文件")
    planning.add_argument("--discover", action="store_true", help="用 Brave Search 查找公开帖子候选")
    args = parser.parse_args()
    from analysis_agent.project import discover, draft, load_project

    if args.command == "plan":
        from analysis_agent.settings import load_directions

        brief = Path(args.brief).read_text(encoding="utf-8-sig")
        standards = Path(args.standards).read_text(encoding="utf-8-sig") if args.standards else ""
        project = draft(brief, standards, presets=load_directions(args.directions))
        if args.discover:
            project = discover(project)
        with Path(args.output).open("x", encoding="utf-8") as stream:
            stream.write(encode(project) + "\n")
        return
    project = None
    if args.project:
        path = Path(args.project).resolve()
        project = load_project(path)
        args.db = args.db or path.parent / f"{path.stem}.data" / "analysis.sqlite"
    agent = AnalysisAgent(args.directions, args.db, project=project)
    if args.command == "review":
        from analysis_agent.legacy.review.review_web import create_app

        create_app(agent, active_project=project).run(host="127.0.0.1", port=args.port)
    elif args.command == "report":
        from analysis_agent.report import build_report

        print(encode(build_report(agent)))
    elif args.command == "reanalyze":
        import config
        from analysis_agent.replay import reanalyze

        if not config.MIMO_API_KEY:
            parser.error("reanalyze 需要设置 MIMO_API_KEY")
        if args.limit is not None and args.limit < 1:
            parser.error("--limit 至少为 1")
        result = reanalyze(agent, resume=args.resume, use_memory=not args.no_memory, limit=args.limit)
        print(encode(result))
        if not result["available"] or any(not post["complete"] for post in result["posts"]):
            raise SystemExit(1)
    elif args.command == "validate-dataset":
        from analysis_agent.evaluation import (
            dataset_preflight_summary,
            load_dataset,
            repeated_comment_urls,
            validate_score_inputs,
        )
        from analysis_agent.refinement import validate_refinement_inputs

        try:
            dataset = load_dataset(agent, args.dataset)
            if args.holdout:
                holdout = load_dataset(agent, args.holdout)
                validate_refinement_inputs(agent, dataset, holdout)
                summary = {
                    "development": dataset_preflight_summary(agent, dataset),
                    "holdout": dataset_preflight_summary(agent, holdout),
                }
                summary["holdout"]["repeated_comment_urls"] = repeated_comment_urls(dataset, holdout)
            else:
                validate_score_inputs(dataset, agent.evaluation_weights)
                summary = {"dataset": dataset_preflight_summary(agent, dataset)}
        except (OSError, ValueError) as error:
            parser.error(str(error))
        print(encode(summary))
    elif args.command == "refine":
        import config
        from analysis_agent.refinement import refine

        if project is None or not config.MIMO_API_KEY:
            parser.error("refine 需要 --project 和 MIMO_API_KEY")
        output = Path(args.output)
        if output.exists():
            parser.error("请指定尚不存在的候选项目文件")
        try:
            candidate, report = refine(agent, project, args.development, args.holdout)
        except ValueError as error:
            parser.error(str(error))
        with output.open("x", encoding="utf-8") as stream:
            stream.write(encode(candidate) + "\n")
        print(encode(report))
    elif args.command == "export-reviewed":
        from analysis_agent.evaluation import export_reviewed

        dataset = export_reviewed(agent)
        if not dataset:
            parser.error("当前配置没有人工标注可导出")
        with Path(args.output).open("x", encoding="utf-8") as stream:
            stream.write(encode(dataset) + "\n")
    else:
        from analysis_agent.evaluation import compare_project, compare_results, evaluate, load_dataset

        if args.candidate:
            result = compare_project(agent, load_dataset(agent, args.dataset), load_project(args.candidate))
        elif args.compare_context or args.compare_title:
            result = compare_results(
                evaluate(
                    agent,
                    args.dataset,
                    use_memory=False,
                    include_post_context=not args.compare_context,
                    include_title=not args.compare_title,
                ),
                evaluate(agent, args.dataset, use_memory=False),
            )
        else:
            result = evaluate(agent, args.dataset, use_memory=not args.no_memory)
            if args.compare_memory:
                baseline = evaluate(agent, args.dataset, use_memory=False)
                comparison = compare_results(baseline, result)
                comparison["with_memory"] = comparison.pop("candidate")
                comparison["without_memory"] = comparison.pop("baseline")
                result = comparison
        print(encode(result))


if __name__ == "__main__":
    main()
