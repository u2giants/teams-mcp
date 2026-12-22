from teams_mcp.routing import Ask, Incoming, route, text_from_html

ME = "me"
P = "person"


def ask(ref, mid, created="2026-01-01T00:00:00Z", status="open", who=P, chat="c1"):
    return Ask(ref, chat, mid, who, created, status)


def msg(text="ok", quoted=(), sender=P, created="2026-01-02T00:00:00Z", chat="c1"):
    return Incoming("m-new", chat, sender, created, text, tuple(quoted))


def test_route_quoted():
    r = route(msg(quoted=["m2"]), [ask("Q-AAAA", "m1"), ask("Q-BBBB", "m2")], ME)
    assert (r.kind, r.ref) == ("quoted", "Q-BBBB")


def test_route_tag():
    r = route(msg("re [Q-AAAA] yes"), [ask("Q-AAAA", "m1"), ask("Q-BBBB", "m2")], ME)
    assert (r.kind, r.ref) == ("tag", "Q-AAAA")


def test_route_single_open():
    r = route(msg(), [ask("Q-AAAA", "m1"), ask("Q-BBBB", "m2", status="answered")], ME)
    assert (r.kind, r.ref) == ("single", "Q-AAAA")


def test_route_ambiguous_two_open():
    r = route(msg(), [ask("Q-AAAA", "m1"), ask("Q-BBBB", "m2")], ME)
    assert r.kind == "ambiguous" and r.ref is None and set(r.candidates) == {"Q-AAAA", "Q-BBBB"}


def test_route_quote_unknown_falls_through():
    r = route(msg(quoted=["other"]), [ask("Q-AAAA", "m1"), ask("Q-BBBB", "m2")], ME)
    assert r.kind == "ambiguous"


def test_route_tag_other_recipient_ignored():
    r = route(msg("[Q-CCCC]"), [ask("Q-AAAA", "m1"), ask("Q-CCCC", "m3", who="someone-else")], ME)
    assert (r.kind, r.ref) == ("single", "Q-AAAA")


def test_route_ignores_own_messages():
    assert route(msg(sender=ME), [ask("Q-AAAA", "m1")], ME).kind == "own"


def test_route_message_before_ask_unsolicited():
    r = route(msg(created="2025-12-31T00:00:00Z"), [ask("Q-AAAA", "m1")], ME)
    assert r.kind == "unsolicited"


def test_route_quote_of_answered_ask_still_routes():
    r = route(msg(quoted=["m1"]), [ask("Q-AAAA", "m1", status="answered")], ME)
    assert (r.kind, r.ref) == ("quoted", "Q-AAAA")


def test_text_from_html_strips_tags():
    t = text_from_html('<attachment id="1">quoted</attachment><p>Hi &amp; <script>alert(1)</script><b>yes</b></p>')
    assert t == "Hi & yes"


def test_route_group_ask_quoted_by_any_member():
    r = route(msg(quoted=["m1"]), [ask("Q-AAAA", "m1", who="")], ME)
    assert (r.kind, r.ref) == ("quoted", "Q-AAAA")


def test_route_group_ask_by_tag():
    r = route(msg("[Q-AAAA] yes"), [ask("Q-AAAA", "m1", who=""), ask("Q-BBBB", "m2", who="")], ME)
    assert (r.kind, r.ref) == ("tag", "Q-AAAA")


def test_route_group_ask_never_guessed():
    one, two = ask("Q-AAAA", "m1", who=""), ask("Q-BBBB", "m2", who="")
    assert route(msg("yes"), [one], ME).kind == "unsolicited"
    assert route(msg("yes"), [one, two], ME).kind == "unsolicited"
    assert route(msg("yes", quoted=["other"]), [one], ME).kind == "unsolicited"


def test_route_group_ask_does_not_disturb_personal_ask():
    r = route(msg("yes"), [ask("Q-AAAA", "m1", who=""), ask("Q-BBBB", "m2")], ME)
    assert (r.kind, r.ref) == ("single", "Q-BBBB")


def test_route_group_ask_other_chat_ignored():
    assert route(msg(quoted=["m1"]), [ask("Q-AAAA", "m1", who="", chat="c2")], ME).kind == "unsolicited"
