"""The system diagram, the monitoring diagram, and the inside of each service."""

from style import (AMBER, BLUE, INDIGO, INDIGO_D, MINT, NAVY, ORANGE, ORANGE_D, PALE, PANEL_EDGE, SLATE, SLATE_D, TEAL,
                   TEAL_D, TEAL_M, box, dot, line, rect, svg, text)


def architecture():
    b = [box(60, 8, 250, 58, "Client applications", ["an institution's own systems"], "caller", 16),
         box(430, 8, 250, 58, "Portal", ["Next.js  :3000"], "caller", 16),
         line([(185, 66), (185, 107)], BLUE), dot(185, 80, 1, BLUE), text(202, 88, "API key", 13.5, NAVY, "bold", "start"),
         line([(555, 66), (555, 107)], BLUE), dot(555, 80, 1, BLUE),
         text(572, 88, "signed token (JWT)", 13.5, NAVY, "bold", "start"),
         box(15, 110, 730, 56, "APISIX gateway", ["TLS, routing, rate limit"], "gateway", 17, 13.5)]
    # The three services and the model servers
    b += [rect(15, 214, 730, 142, MINT, TEAL, 2, 14),
          text(251, 238, "APPLICATION SERVICES", 13.5, TEAL_D, "bold"),
          box(30, 250, 185, 92, "auth-service", [":8081", "users, institutions,", "API keys"], mono_first=True),
          box(240, 250, 205, 92, "platform-core-service", [":8095", "catalogue, tiers,", "policies, usage"], mono_first=True),
          box(570, 250, 160, 92, "inference-service", [":8090", "runs the model calls"], mono_first=True),
          line([(122, 166), (122, 247)], BLUE), dot(122, 184, 2, BLUE),
          text(139, 189, "may this caller proceed?", 13.5, NAVY, "bold", "start"),
          line([(372, 166), (372, 247)], BLUE), dot(372, 184, 3, BLUE),
          text(389, 189, "portal requests", 13.5, NAVY, "bold", "start"),
          line([(650, 166), (650, 247)], BLUE), dot(650, 184, 3, BLUE),
          text(633, 189, "inference requests", 13.5, NAVY, "bold", "end"),
          line([(570, 296), (448, 296)], TEAL_M), dot(554, 296, 4, TEAL_M),
          text(504, 279, "find the service", 13, TEAL_D, "bold"),
          box(850, 250, 140, 92, "Model servers", ["Triton,", "OpenAI-compatible", "(external)"], "model", 15.5, 12.5),
          line([(730, 296), (847, 296)], INDIGO), dot(762, 296, 5, INDIGO),
          text(799, 279, "run the model", 13, INDIGO_D, "bold")]
    # Data stores
    b += [rect(15, 494, 400, 130, PALE, PANEL_EDGE, 1.5, 12), text(97, 517, "DATA STORES", 13.5, SLATE_D, "bold", "start"),
          box(30, 530, 165, 76, "Redis", ["keys, limits, cache"], "store"),
          box(215, 530, 185, 76, "PostgreSQL", ["auth and core databases"], "store"),
          line([(80, 356), (80, 527)], SLATE_D, dash=True), text(90, 455, "limits, cache", 13, SLATE_D, "bold", "start"),
          line([(190, 342), (190, 400), (262, 400), (262, 527)], SLATE_D),
          line([(360, 342), (360, 527)], SLATE_D),
          text(272, 455, "read, write", 13, SLATE_D, "bold", "start"),
          text(370, 455, "read, write", 13, SLATE_D, "bold", "start"),
          box(200, 672, 225, 52, "Scheduled jobs", ["usage roll-up, reminders, report"], "async", 14.5, 12.5),
          line([(312, 672), (312, 609)], ORANGE), text(322, 653, "read, write", 13, ORANGE_D, "bold", "start")]
    # Kafka and what reads it
    b += [rect(540, 404, 450, 212, AMBER, ORANGE, 2, 14),
          text(975, 427, "BACKGROUND WORK", 13.5, ORANGE_D, "bold", "end"),
          box(560, 440, 415, 52, "Kafka", ["usage spans, notification events"], "async", 15.5),
          line([(520, 356), (520, 382), (600, 382), (600, 437)], ORANGE), text(560, 375, "events", 13, ORANGE_D, "bold"),
          line([(690, 342), (690, 437)], ORANGE), dot(690, 376, 6, ORANGE),
          text(707, 381, "usage spans", 13, ORANGE_D, "bold", "start"),
          box(560, 540, 195, 56, "payperuse consumer", ["bills each request"], "async", 14.5, 12.5),
          box(780, 540, 195, 56, "notifications consumer", ["sends notification emails"], "async", 14.5, 12.5),
          line([(657, 492), (657, 537)], ORANGE), dot(657, 507, 7, ORANGE),
          text(674, 517, "spans", 13, ORANGE_D, "bold", "start"),
          line([(877, 492), (877, 537)], ORANGE), dot(877, 507, 7, ORANGE),
          text(894, 517, "events", 13, ORANGE_D, "bold", "start"),
          line([(560, 568), (403, 568)], ORANGE), dot(525, 568, 8, ORANGE),
          text(465, 557, "charges, usage", 12.5, ORANGE_D, "bold"),
          line([(877, 596), (877, 669)], SLATE), dot(877, 636, 9, SLATE), text(894, 641, "email", 13, SLATE_D, "bold", "start"),
          box(780, 672, 195, 52, "SMTP mail server", ["external"], "external", 14.5, 12.5)]
    return svg(1000, 728, b, "AI Switch system diagram")


def observability():
    b = []

    def lane(y, h, title, cells, targets):
        """Boxes from left to right, then one or more targets stacked at the end."""
        b.extend([rect(4, y, 992, h, PALE, PANEL_EDGE, 1.5, 12), text(22, y + 25, title, 14.5, NAVY, "bold", "start")])
        gap, end_gap, end_w = 30, 48, 250
        w = (992 - 36 - end_w - end_gap - gap * (len(cells) - 1)) / len(cells)
        mid = y + 36 + (h - 48) / 2
        end_h = 56 if len(targets) == 1 else 48
        for i, (name, sub, kind) in enumerate(cells):
            x = 22 + i * (w + gap)
            b.append(box(round(x, 1), mid - 28, round(w, 1), 56, name, [sub], kind, 14, 12))
            if i:
                b.append(line([(round(x - gap, 1), mid), (round(x - 3, 1), mid)], SLATE_D))
        x0, x1 = 978 - end_w - end_gap, 978 - end_w
        for i, (name, sub, kind) in enumerate(targets):
            ty = mid + (i - (len(targets) - 1) / 2) * 60
            points = [(x0, mid), (x1 - 3, mid)] if ty == mid else [
                (x0, mid), (x0 + 16, mid), (x0 + 16, ty), (x1 - 3, ty)]
            b.extend([line(points, SLATE_D), box(x1, ty - end_h / 2, end_w, end_h, name, [sub], kind, 14, 12)])

    lane(8, 104, "Logs, from every service and worker",
         [("Services and workers", "structured JSON logs", "service"), ("Fluent Bit", "ships the logs", "async"),
          ("OpenSearch", "logs-*", "store")],
         [("OpenSearch Dashboards", "search  :5601", "plain")])
    lane(126, 164, "Traces, from inference-service only",
         [("inference-service", "spans", "service"), ("Kafka", "kafka-topic-otel-trace", "async"),
          ("Fluent Bit", "ships the spans", "async"), ("OpenSearch", "traces-*", "store")],
         [("platform-core-service", "trace search", "service"), ("OpenSearch Dashboards", "search  :5601", "plain")])
    lane(304, 224, "Metrics, from inference-service only",
         [("inference-service", "/enterprise/metrics", "service"), ("Prometheus", "collects and stores", "store")],
         [("Grafana", "charts  :3001", "plain"), ("Alertmanager", "firing alerts", "plain"),
          ("platform-core-service", "error rate and latency alerts", "service")])
    return svg(1000, 536, b, "Logs, traces and metrics")


def service_panel(name, port, height, rows):
    """The frame of a service, with its layers inside. rows: x, y, w, title, sub."""
    return [rect(4, 8, 640, height, MINT, TEAL, 2, 14), text(324, 34, f"{name}  {port}", 14, TEAL_D, "bold")] + [
        box(x, y, w, 56, title, [sub], "service", 15, 12.5) for x, y, w, title, sub in rows]


def down(x, y1, y2, s):
    return [line([(x, y1), (x, y2 - 3)], TEAL_M), text(x + 10, (y1 + y2) / 2 + 4, s, 12.5, TEAL_D, "bold", "start")]


def outside(points, colour, dark, s):
    """An arrow to something outside the service, labelled above its last part."""
    return [line(points, colour), text(738, points[-1][1] - 8, s, 12.5, dark, "bold")]


def components_auth():
    b = service_panel("AUTH-SERVICE", ":8081", 324, [
        (24, 52, 360, "routes", "API endpoints"),
        (464, 52, 160, "dependencies", "caller, role, institution"),
        (24, 156, 600, "services", "business rules"),
        (24, 260, 240, "core", "keys, hashing, config"),
        (344, 260, 280, "repositories", "data access")])
    b += [line([(384, 80), (461, 80)], TEAL_M), text(422, 71, "calls", 12.5, TEAL_D, "bold")]
    b += down(204, 108, 156, "calls") + down(144, 212, 260, "uses") + down(484, 212, 260, "reads, writes")
    b += [box(812, 8, 178, 52, "Redis", [], "store"), box(812, 84, 178, 52, "Kafka", [], "async"),
          box(812, 160, 178, 52, "SMTP mail server", ["external"], "external", 15, 12.5),
          box(812, 262, 178, 52, "PostgreSQL", ["auth and core databases"], "store", 15, 12.5)]
    b += outside([(624, 170), (664, 170), (664, 34), (809, 34)], SLATE_D, SLATE_D, "keys, flags, cache")
    b += outside([(624, 184), (678, 184), (678, 110), (809, 110)], ORANGE, ORANGE_D, "events")
    b += outside([(624, 198), (809, 198)], SLATE, SLATE_D, "account emails")
    b += outside([(624, 288), (809, 288)], SLATE_D, SLATE_D, "SQL")
    return svg(1000, 340, b, "Inside auth-service")


def components_platform_core():
    b = service_panel("PLATFORM-CORE-SERVICE", ":8095", 400, [
        (24, 62, 600, "routes", "API endpoints"),
        (24, 178, 600, "services", "catalogue, policies, usage, alerts, notifications"),
        (24, 324, 600, "repositories", "data access")])
    b += down(324, 118, 178, "calls") + down(324, 234, 324, "reads, writes")
    b += [box(812, 8, 178, 48, "Redis", [], "store"), box(812, 72, 178, 48, "OpenSearch", [], "store"),
          box(812, 136, 178, 52, "Prometheus", ["and Alertmanager"], "store", 14.5, 12.5),
          box(812, 204, 178, 48, "Kafka", [], "async"),
          box(812, 296, 178, 48, "PostgreSQL, core", [], "store", 15), box(812, 360, 178, 48, "PostgreSQL, auth", [], "store", 15)]
    b += outside([(624, 188), (658, 188), (658, 32), (809, 32)], SLATE_D, SLATE_D, "cache")
    b += outside([(624, 198), (670, 198), (670, 96), (809, 96)], SLATE_D, SLATE_D, "search traces")
    b += outside([(624, 208), (682, 208), (682, 162), (809, 162)], SLATE_D, SLATE_D, "metrics, rules")
    b += outside([(624, 228), (809, 228)], ORANGE, ORANGE_D, "events")
    b += outside([(624, 340), (670, 340), (670, 320), (809, 320)], SLATE_D, SLATE_D, "SQL")
    b += outside([(624, 364), (670, 364), (670, 384), (809, 384)], SLATE_D, SLATE_D, "SQL, read only")
    return svg(1000, 416, b, "Inside platform-core-service")


def components_inference():
    b = service_panel("INFERENCE-SERVICE", ":8090", 412, [
        (24, 52, 600, "routes", "API endpoints"),
        (24, 148, 600, "orchestrator", "picks the task service"),
        (24, 244, 600, "services", "one per task"),
        (24, 348, 280, "PII guardrail", "find and mask"),
        (344, 348, 280, "resolver", "5 minute memory cache")])
    b += (down(324, 108, 148, "calls") + down(324, 204, 244, "calls") + down(164, 300, 348, "chat only")
          + down(484, 300, 348, "find the service"))
    b += [box(812, 52, 178, 56, "Kafka", [], "async"),
          box(812, 244, 178, 56, "Model servers", ["external"], "model", 15.5, 12.5),
          box(812, 348, 178, 56, "platform-core-service", [], "service", 14.5)]
    b += outside([(624, 80), (809, 80)], ORANGE, ORANGE_D, "spans")
    b += outside([(624, 272), (809, 272)], INDIGO, INDIGO_D, "run, or try the")
    b += [text(738, 289, "fallback", 12.5, INDIGO_D, "bold")]
    b += outside([(624, 376), (809, 376)], TEAL_M, TEAL_D, "on a cache miss")
    b += [line([(164, 404), (164, 446), (901, 446), (901, 407)], TEAL_M),
          text(738, 438, "policies, audit rows", 12.5, TEAL_D, "bold")]
    return svg(1000, 456, b, "Inside inference-service")


DIAGRAMS = {
    "architecture": architecture,
    "observability": observability,
    "components-auth-service": components_auth,
    "components-platform-core-service": components_platform_core,
    "components-inference-service": components_inference,
}
