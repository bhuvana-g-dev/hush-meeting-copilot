from hush.coach import Coach


def make_coach(goal="deadline budget", name="Bhuvana") -> Coach:
    return Coach(goal, name, cooldown=30.0, clock=lambda: 0.0)


def test_quiet_when_nothing_relevant():
    insight = make_coach().evaluate("Let's start with the weather update.")
    assert insight.nudge is None
    assert insight.notes == []


def test_name_called_wins_over_everything():
    insight = make_coach().evaluate("Bhuvana, what about the deadline?")
    assert insight.nudge.kind == "called"
    assert "asked" in insight.nudge.title


def test_open_floor_on_goal_topic_suggests_question():
    nudge = make_coach().evaluate("Any questions about the budget?").nudge
    assert nudge.kind == "ask"
    assert "budget" in nudge.question


def test_goal_matching_ignores_plurals_and_tense():
    assert make_coach("deadline").evaluate("The deadlines are moving.").nudge.kind == "mention"
    assert make_coach("approve").evaluate("It was approved.").nudge.kind == "resolved"


def test_resolved_goal_topic():
    assert make_coach().evaluate("We decided the budget is final.").nudge.kind == "resolved"


def test_risk_topic_flags_and_notes():
    insight = make_coach().evaluate("Please keep the NDA details confidential.")
    assert insight.nudge.kind == "risk"
    assert [n.kind for n in insight.notes] == ["risk"]


def test_action_item_note_without_goal():
    insight = Coach().evaluate("I will send the report by Friday.")
    assert [n.kind for n in insight.notes] == ["action"]
    assert insight.nudge is None


def test_questions_do_not_become_notes():
    assert Coach().evaluate("Can you confirm the deadline?").notes == []


def test_decision_note():
    assert [n.kind for n in Coach().evaluate("We agreed on option B.").notes] == ["decision"]


def test_whole_word_matching_avoids_false_positives():
    assert Coach().evaluate("Let's praise the team.").notes == []  # "raise" inside "praise"
    assert Coach("art").evaluate("The party starts at noon.").nudge is None


def test_repeated_nudge_is_rate_limited():
    now = [0.0]
    coach = Coach("budget", cooldown=30.0, clock=lambda: now[0])
    assert coach.evaluate("The budget is tight.").nudge is not None
    now[0] = 10.0
    assert coach.evaluate("The budget is still tight.").nudge is None
    now[0] = 45.0
    assert coach.evaluate("The budget again.").nudge is not None


def test_notes_are_not_rate_limited():
    coach = Coach(cooldown=30.0, clock=lambda: 0.0)
    assert coach.evaluate("I will send it.").notes
    assert coach.evaluate("I will send it again.").notes


def test_configure_changes_topics_midway():
    coach = Coach("budget")
    assert coach.evaluate("The roadmap is ready.").nudge is None
    coach.configure("roadmap", "")
    assert coach.evaluate("The roadmap is ready.").nudge.kind == "mention"


def test_empty_sentence_is_ignored():
    assert make_coach().evaluate("   ").nudge is None
