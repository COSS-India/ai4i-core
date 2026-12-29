"""The step by step flows: setup, sign-in, access check, inference request, billing."""

from style import (AMBER, BLUE, GREEN, GREY, INDIGO, INK, MINT, NAVY, ORANGE, ORANGE_D, PALE, PANEL_EDGE, SLATE, SLATE_D,
                   TEAL, TEAL_D, TEAL_M, WHITE, Sequence, box, dot, label, line, rect, svg, text)


def admin_setup():
    xs, w = [22, 266, 510, 754], 222
    b = [rect(4, 8, 992, 108, MINT, TEAL, 1.8, 12), text(22, 33, "ADOPTER ADMIN", 13.5, TEAL_D, "bold", "start"),
         rect(4, 172, 992, 108, "#f5f9ff", BLUE, 1.8, 12), text(22, 197, "INSTITUTION ADMIN", 13.5, NAVY, "bold", "start")]
    rows = [(44, "service", TEAL_M, [("1. Register the model", "and its version"), ("2. Create the service", "test it, publish it"),
                                     ("3. Create a tier", "quotas and rate limit"), ("4. Create the institution", "assign tier and budget")]),
            (208, "caller", BLUE, [("5. Open the setup link", "set a password"), ("6. Add users", "each gets a setup link"),
                                   ("7. Create an Application", "PII policies, fallbacks"), ("8. Create an API key", "with a budget share")])]
    for y, kind, colour, cells in rows:
        for i, (title, sub) in enumerate(cells):
            b.append(box(xs[i], y, w, 58, title, [sub], kind, 15, 13))
            if i:
                b.append(line([(xs[i] - 22, y + 29), (xs[i] - 3, y + 29)], colour))
    b += [line([(865, 102), (865, 144), (200, 144), (200, 205)], TEAL_M), label(532, 149, "setup link by email", 13.5, TEAL_D),
          line([(865, 266), (865, 333)], BLUE), text(875, 311, "API key", 13.5, NAVY, "bold", "start"),
          box(754, 336, 222, 58, "9. Client application", ["calls the inference APIs"], "caller", 15, 13)]
    return svg(1000, 402, b, "Setting up an institution")


def access_check():
    s = Sequence({"caller": (130, 190, "caller", "Caller", "portal or client application"),
                  "gateway": (380, 150, "gateway", "APISIX", "gateway"),
                  "auth": (630, 160, "service", "auth-service", ":8081"),
                  "target": (880, 190, "service", "Target service", "platform-core or inference")}, 470)
    s.step(108, "caller", "gateway", BLUE, "request", "JWT or API key", WHITE)
    s.step(168, "gateway", "auth", BLUE, "/auth/validate", "method and path", WHITE)
    s.note(204, "auth", "identifies the caller, checks permission and limits")
    s.step(276, "auth", "gateway", TEAL, "200", "identity headers", WHITE, True)
    s.step(336, "gateway", "target", BLUE, "request", "identity headers added", WHITE, mid=505)
    s.step(392, "target", "gateway", TEAL, "response", None, WHITE, True, mid=755)
    s.step(440, "gateway", "caller", TEAL, "response", None, WHITE, True)
    return svg(1000, 474, s.body(), "How every request is checked")


def api_request():
    s = Sequence({"client": (62, 112, "caller", "Client", "application"),
                  "gateway": (213, 128, "gateway", "APISIX", "gateway"),
                  "auth": (372, 134, "service", "auth-service", ":8081"),
                  "inference": (540, 148, "service", "inference-service", ":8090"),
                  "core": (703, 132, "service", "platform-core", ":8095"),
                  "model": (846, 112, "model", "Model server", "external"),
                  "kafka": (951, 84, "async", "Kafka", "spans")}, 1004)
    s.panel(134, 334, "Authorise")
    s.panel(346, 826, "Infer")
    s.panel(892, 992, "Record", AMBER, ORANGE, ORANGE)
    s.step(108, "client", "gateway", BLUE, "request", "API key", WHITE)
    s.step(170, "gateway", "auth", BLUE, "validate", "key, method, path")
    s.note(200, "auth", "checks the key, permission and limits")
    s.step(268, "auth", "gateway", TEAL, "200", "identity headers", reply=True)
    s.note(296, "gateway", "counts the rate limit")
    s.step(384, "gateway", "inference", BLUE, "request", "identity headers added", mid=456)
    s.step(436, "inference", "core", TEAL_M, "find the service", "if not in memory")
    s.step(488, "core", "inference", TEAL, "endpoint, settings", reply=True)
    s.note(506, "inference", "checks published status and tier")
    s.note(544, "inference", "chat with a PII policy: masks the prompt")
    s.step(612, "inference", "model", INDIGO, "run the model", mid=776)
    s.step(664, "inference", "model", INDIGO, "try the next fallback", "timeout, no connection or 5xx", mid=752)
    s.step(720, "model", "inference", TEAL, "result", reply=True, mid=776)
    s.note(738, "inference", "chat with a PII policy: restores or masks the reply")
    s.step(806, "inference", "gateway", TEAL, "response", reply=True, mid=456)
    s.step(860, "gateway", "client", TEAL, "response", bg=WHITE, reply=True)
    s.step(944, "inference", "kafka", ORANGE, "usage and trace spans", "sent after the reply", AMBER, mid=770)
    return svg(1000, 1008, s.body(), "One inference request")


def sign_in():
    s = Sequence({"user": (170, 104, "caller", "User", "in a browser"),
                  "portal": (310, 110, "caller", "Portal", ":3000"),
                  "gateway": (460, 120, "gateway", "APISIX", "gateway"),
                  "auth": (630, 130, "service", "auth-service", ":8081"),
                  "redis": (785, 110, "store", "Redis", "sign-in state"),
                  "target": (928, 122, "service", "Target service", "core or inference")}, 882)
    s.panel(84, 338, "Sign in")
    s.panel(350, 580, "Each request")
    s.panel(592, 756, "Allowed", GREEN, TEAL, TEAL_M)
    s.panel(768, 878, "Refused", AMBER, ORANGE, ORANGE)
    s.step(118, "user", "portal", BLUE, "sign in", "email, password")
    s.step(170, "portal", "gateway", BLUE, "/auth/login")
    s.step(210, "gateway", "auth", BLUE, "forward", "no token needed")
    s.note(242, "auth", "checks the account, the institution, then the password")
    s.step(306, "auth", "portal", TEAL, "access token, refresh token", "valid 60 minutes, 7 days", reply=True, mid=470)
    s.step(384, "portal", "gateway", BLUE, "request", "access token")
    s.step(436, "gateway", "auth", BLUE, "/auth/validate")
    s.note(452, "auth", "checks the signature (RS256) and expiry")
    s.step(514, "auth", "redis", SLATE_D, "signed out?")
    s.note(534, "auth", "checks that the role holds the permission")
    s.step(626, "auth", "gateway", TEAL, "200", "identity headers", GREEN, True)
    s.step(682, "gateway", "target", BLUE, "request", "identity headers added", GREEN, mid=565)
    s.step(738, "target", "portal", TEAL, "response", None, GREEN, True, mid=565)
    s.step(802, "auth", "gateway", ORANGE, "401 or 403", None, AMBER, True)
    s.step(850, "gateway", "portal", ORANGE, "error", "not forwarded", AMBER, True)
    return svg(1000, 886, s.body(), "Signing in, and the check on every later request")


def billing():
    b = [box(4, 41, 160, 66, "inference-service", ["runs the request"], "service"),
         box(278, 41, 120, 66, "Kafka", ["usage spans"], "async"),
         rect(500, 14, 205, 120, AMBER, ORANGE, 2, 12), text(602, 40, "payperuse consumer", 15.5, ORANGE_D, "bold")]
    b += [text(602, 64 + i * 19, s, 13, SLATE_D) for i, s in enumerate(
        ["price the units", "add to budget and quota", "write the usage row", "compare with the limits"])]
    b += [rect(790, 14, 206, 120, GREY, SLATE, 1.8, 10), text(893, 40, "PostgreSQL, core", 15.5, SLATE_D, "bold")]
    for i, (name, note) in enumerate([("budget_usage", "per key"), ("quota_usage", "per month"), ("usage_events", "per request")]):
        b += [text(804, 68 + i * 24, name, 12.5, INK, anchor="start", mono=True),
              text(982, 68 + i * 24, note, 12.5, SLATE_D, anchor="end")]
    b += [line([(164, 74), (275, 74)], ORANGE), dot(180, 74, 1, ORANGE), text(233, 62, "units used", 13, ORANGE_D, "bold"),
          line([(398, 74), (497, 74)], ORANGE), dot(414, 74, 2, ORANGE), text(455, 62, "read", 13, ORANGE_D, "bold"),
          line([(705, 74), (787, 74)], ORANGE), dot(721, 74, 3, ORANGE), text(756, 62, "charge", 13, ORANGE_D, "bold")]
    # The two outcomes
    b += [rect(4, 192, 486, 312, MINT, TEAL, 1.8, 14), text(22, 217, "A BUDGET OR QUOTA IS USED UP", 13.5, TEAL_D, "bold", "start"),
          rect(510, 192, 486, 312, AMBER, ORANGE, 1.8, 14), text(528, 217, "AN ALERT LEVEL IS CROSSED", 13.5, ORANGE_D, "bold", "start"),
          line([(560, 134), (560, 162), (330, 162), (330, 235)], ORANGE), dot(330, 180, 4, ORANGE),
          text(313, 181, "mark the limit", 13, ORANGE_D, "bold", "end"),
          line([(645, 134), (645, 162), (836, 162), (836, 235)], ORANGE), dot(836, 180, 6, ORANGE),
          text(853, 181, "event", 13, ORANGE_D, "bold", "start"),
          box(22, 238, 450, 52, "auth-service", ["internal API"], "service", 15, 12.5),
          line([(330, 290), (330, 337)], TEAL_M), dot(330, 305, 5, TEAL_M),
          text(347, 316, "set the flag", 13, TEAL_D, "bold", "start"),
          box(22, 340, 450, 52, "Redis", ["the key's record"], "store", 15, 13),
          line([(330, 392), (330, 439)], SLATE_D), text(347, 418, "next request", 13, SLATE_D, "bold", "start"),
          box(22, 442, 450, 44, "Refused with a 429", [], "plain", 15),
          box(528, 238, 450, 52, "Kafka", ["notification.events"], "async", 15, 12.5, True),
          line([(836, 290), (836, 337)], ORANGE), dot(836, 305, 7, ORANGE), text(853, 316, "read", 13, ORANGE_D, "bold", "start"),
          box(528, 340, 450, 52, "notifications consumer", ["sends the email"], "async", 15, 13),
          line([(836, 392), (836, 439)], SLATE), dot(836, 407, 8, SLATE), text(853, 418, "email", 13, SLATE_D, "bold", "start"),
          box(528, 442, 450, 44, "Institution users", [], "caller", 15)]
    return svg(1000, 512, b, "Billing and limits")


DIAGRAMS = {
    "workflow-admin-setup": admin_setup,
    "workflow-sign-in": sign_in,
    "workflow-access-check": access_check,
    "workflow-api-request": api_request,
    "workflow-billing": billing,
}
