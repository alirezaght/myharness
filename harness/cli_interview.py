"""`harness interview ...`: the CLI side of the Interview Engine; Claude Code relays its output."""

import argparse
import json

from harness.cli_commands import _controller
from harness.cli_decision import registry_for
from harness.interview import InterviewEngine
from harness.state_models import ProposalStatus, Question, QuestionKind, SkipSource

DECISIONS = {
    "accept": ProposalStatus.ACCEPTED,
    "reject": ProposalStatus.REJECTED,
    "modify": ProposalStatus.MODIFIED,
}


def print_question(engine: InterviewEngine, question: Question) -> None:
    tag = " (decision)" if question.kind is QuestionKind.DECISION else ""
    print(f"Q{question.id} [{question.topic}]{tag} {question.text}")
    pending = engine.pending_proposals(question.id)
    task = engine.task_id
    for proposal in pending:
        print(f"  P{proposal.id} {proposal.title}: {proposal.recommendation}")
        print(f"  rationale: {proposal.rationale}")
        print(f"  decide: harness interview decide {task} {proposal.id} accept|reject|modify")
    if question.kind is QuestionKind.DECISION and not pending:
        print(
            f"  recommendation needed: harness interview propose {task} {question.id}"
            " --title ... --recommendation ... --rationale ..."
        )


def cmd_interview(args: argparse.Namespace) -> int:
    with _controller(args) as controller:
        registry = None
        if args.interview_action == "decide":
            registry = registry_for(controller, args.task_id, args.decisions)
        engine = InterviewEngine(controller, args.task_id, registry)
        action = args.interview_action
        if action == "next":
            asked = engine.next(group=args.group)
            for question in asked:
                print_question(engine, question)
            unresolved = len(engine.effective_questions("open"))
            if not asked and unresolved:
                print(
                    f"no questions left to ask; {unresolved} open question(s) stay unresolved"
                    f" (see: harness interview checklist {args.task_id})"
                )
            elif not asked:
                print("no open questions")
        elif action == "walk":
            seeded = engine.walk()
            print(
                f"full interview: {seeded} catalogue question(s) opened; "
                f"ask them with: harness interview next {args.task_id}"
            )
        elif action == "answer":
            question = engine.answer(args.question_id, " ".join(args.text), args.supersedes)
            print(f"Q{question.id} answered")
        elif action == "unknown":
            question = engine.unknown(args.question_id)
            print(f"Q{question.id} unresolved (developer does not know)")
        elif action == "skip":
            question = engine.skip(args.question_id, SkipSource(args.source), args.ref)
            print(f"Q{question.id} skipped ({question.skip_source} {question.skip_reason})")
        elif action == "ask":
            question = engine.ask(args.topic, " ".join(args.text), decision=args.decision)
            print(f"Q{question.id} added [{question.topic}]")
        elif action == "propose":
            proposal = engine.propose(
                args.question_id, args.title, args.recommendation, args.rationale, args.impact
            )
            print(f"P{proposal.id} pending for Q{args.question_id}")
        elif action == "decide":
            proposal = engine.decide(
                args.proposal_id, DECISIONS[args.verdict], args.response, args.supersedes
            )
            print(f"P{proposal.id} {proposal.status}")
            if engine.last_record is not None:
                record = engine.last_record
                print(f"recorded {record.id} v{record.version} -> {record.path}")
        else:
            view = engine.checklist() if action == "checklist" else engine.summary()
            print(
                json.dumps(view.to_dict(), indent=2, sort_keys=True) if args.json else view.render()
            )
    return 0


def _supersedes(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--supersedes",
        metavar="REF",
        action="append",
        help="an earlier requirement row this replaces: P<id> or Q<id> (repeatable)",
    )


def add_interview_parser(subparsers: argparse._SubParsersAction) -> None:
    interview = subparsers.add_parser("interview", help="adaptive interview and decision checklist")
    actions = interview.add_subparsers(dest="interview_action", required=True)

    def action(name: str, help_text: str) -> argparse.ArgumentParser:
        parser = actions.add_parser(name, help=help_text)
        parser.add_argument("task_id")
        return parser

    action("next", "ask the next open question").add_argument(
        "--group", action="store_true", help="every open question of the same topic"
    )
    action(
        "walk",
        "only on the developer's request: open every catalogue question for the task's depth",
    )
    answer = action("answer", "record the developer's answer")
    answer.add_argument("question_id", type=int)
    answer.add_argument("text", nargs="+")
    _supersedes(answer)
    action("unknown", "the developer does not know; keep the question open").add_argument(
        "question_id", type=int
    )
    skip = action("skip", "skip a question already answered elsewhere or not relevant")
    skip.add_argument("question_id", type=int)
    skip.add_argument("--source", required=True, choices=[str(s) for s in SkipSource])
    skip.add_argument("--ref", required=True, help="decision id, evidence or reason")
    ask = action("ask", "add a follow-up question")
    ask.add_argument("topic")
    ask.add_argument("text", nargs="+")
    ask.add_argument("--decision", action="store_true", help="needs a recommendation")
    propose = action("propose", "attach a recommendation with rationale to a question")
    propose.add_argument("question_id", type=int)
    for flag in ("--title", "--recommendation", "--rationale"):
        propose.add_argument(flag, required=True)
    propose.add_argument("--impact", help="consequences of the decision, recorded with it")
    decide = action("decide", "record the developer's decision on a recommendation")
    decide.add_argument("proposal_id", type=int)
    decide.add_argument("verdict", choices=list(DECISIONS))
    decide.add_argument("--response", help="the developer's change (required for modify)")
    decide.add_argument(
        "--decisions", metavar="PATH", help="registry (default: <repo>/docs/decisions)"
    )
    _supersedes(decide)
    for name, help_text in (
        ("checklist", "unresolved decision checklist (read-only)"),
        ("summary", "requirements with provenance (read-only)"),
    ):
        action(name, help_text).add_argument("--json", action="store_true")
    interview.set_defaults(handler=cmd_interview)
