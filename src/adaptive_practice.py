"""Private, offline recall practice for existing course-board knowledge points."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import course_board
import planner
from planner_core.knowledge.profile import build_profile
from planner_core.knowledge.irt import RaschModel

STATE = "自适应练习.json"
BANK = "练习题库.json"


class PracticeError(planner.PlanError):
    pass


def _state(root):
    data = planner._read_json(Path(root) / STATE, "练习记录")
    if data is None:
        return {"version": 1, "attempts": {}}
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("attempts"), dict):
        raise PracticeError("Unrecognized practice history format.")
    return data


def _point(root, map_path, point_id):
    try:
        courses = course_board.build(root, map_path)["courses"]
    except course_board.BoardError as exc:
        raise PracticeError(str(exc)) from exc
    for course in courses:
        for lesson in course["slides"]:
            for point in lesson["points"] or ():
                if point["id"] == point_id and not lesson["points_stale"]:
                    return course["course_key"], point
    raise PracticeError("This concept has changed. Refresh the Course Board.")


def _question(root, course, point, attempts):
    bank = planner._read_json(Path(root) / BANK, "练习题库")
    if bank is None:
        bank = []
    if not isinstance(bank, list) or any(not isinstance(q, dict) for q in bank):
        raise PracticeError("The question bank must contain a list of questions.")
    questions = []
    for q in bank:
        if q.get("course") != course or q.get("point") != point["id"]:
            continue
        prompt, answer = q.get("prompt"), q.get("answer")
        level = q.get("difficulty", "中等")
        if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000
                or not isinstance(answer, str) or not answer.strip() or len(answer) > 8000
                or level not in ("简单", "中等", "较难")):
            raise PracticeError("A question has an invalid prompt, answer, or difficulty.")
        questions.append((prompt, answer, level))
    if not questions:
        if not point.get("detail"):
            raise PracticeError("Add a concept note or a local practice question before practising this concept.")
        return f"Explain {point['title']} in your own words.", point["detail"], "中等"
    history = [a for a in attempts.values() if a["course"] == course and a["point"] == point["id"]
               and "correct" in a]
    last = max(history, key=lambda a: a["submitted_at"], default=None)
    levels = ("简单", "中等", "较难")
    target = 1 if last is None else min(2, max(0, levels.index(last["difficulty"]) + (1 if last["correct"] else -1)))
    counts = {prompt: sum(a["prompt"] == prompt for a in history) for prompt, _, _ in questions}
    return min(questions, key=lambda q: (abs(levels.index(q[2]) - target), counts[q[0]]))


def start(root, map_path, point_id):
    course, point = _point(root, map_path, point_id)
    with planner.planner_lock(root):
        data = _state(root)
        attempts = data["attempts"]
        pending = next((a for a in attempts.values() if a["course"] == course and a["point"] == point_id
                        and "correct" not in a), None)
        if pending is None:
            prompt, answer, difficulty = _question(root, course, point, attempts)
            pending = {"id": uuid4().hex, "course": course, "point": point_id, "title": point["title"],
                       "prompt": prompt, "answer": answer, "difficulty": difficulty,
                       "started_at": datetime.now(timezone.utc).isoformat()}
            attempts[pending["id"]] = pending
            planner._write_json(Path(root) / STATE, data)
    return {**{key: pending[key] for key in ("id", "course", "point", "title", "prompt", "difficulty")},
            "profile": _profile(attempts, course, point_id)}


def _attempt(data, attempt_id):
    attempt = data["attempts"].get(attempt_id) if isinstance(attempt_id, str) else None
    if attempt is None:
        raise PracticeError("Practice session not found. Start it again from the Course Board.")
    return attempt


def reveal(root, attempt_id):
    with planner.planner_lock(root):
        data = _state(root)
        attempt = _attempt(data, attempt_id)
        if "revealed_at" not in attempt:
            attempt["revealed_at"] = datetime.now(timezone.utc).isoformat()
            planner._write_json(Path(root) / STATE, data)
    return {"answer": attempt["answer"]}


def _profile(attempts, course, point):
    rows = [a for a in attempts.values() if a["course"] == course and "correct" in a]
    events = [{"course_key": course, "topic": a["point"], "kind": "quiz", "value": int(a["correct"]),
               "weight": 0.5, "at": a["submitted_at"], "source": "self_assessment"} for a in rows if a["point"] == point]
    profile = build_profile(events)
    result = profile["courses"][0]["topics"][0] if events else {}
    ability = None
    if len(rows) >= 6 and len({a["prompt"] for a in rows}) >= 3 and len({a["correct"] for a in rows}) == 2:
        model = RaschModel()
        model.fit([{"learner": "local", "item": a["point"] + ":" + a["prompt"], "correct": a["correct"],
                    "weight": 0.5} for a in rows])
        ability = model.ability("local")
    return {"attempts": len(events), "mastery": result.get("mastery"), "ability": ability,
            "source": "self_assessment"}


def submit(root, attempt_id, correct):
    if type(correct) is not bool:
        raise PracticeError("Choose Correct or Needs review.")
    with planner.planner_lock(root):
        data = _state(root)
        attempt = _attempt(data, attempt_id)
        if "revealed_at" not in attempt:
            raise PracticeError("View the reference answer first.")
        duplicate = "correct" in attempt
        if not duplicate:
            end = datetime.fromisoformat(attempt["revealed_at"])
            elapsed = (end - datetime.fromisoformat(attempt["started_at"])).total_seconds()
            attempt.update(correct=correct, elapsed_sec=max(0, int(elapsed)),
                           submitted_at=datetime.now(timezone.utc).isoformat())
            planner._write_json(Path(root) / STATE, data)
    result = _profile(data["attempts"], attempt["course"], attempt["point"])
    return {**result, "duplicate": duplicate, "correct": attempt["correct"]}
