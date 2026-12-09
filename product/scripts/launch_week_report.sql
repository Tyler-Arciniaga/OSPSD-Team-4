-- Launch-week per-person counts for product/docs/LAUNCH_REPORT.md (HW3 §14.1).
--
-- Read-only. Run against the production product database:
--   psql "$PRODUCT_DATABASE_URL" --csv -f product/scripts/launch_week_report.sql > launch_week.csv
--
-- Window: 2026-12-03 00:00 UTC up to 2026-12-10 00:00 UTC (seven days). The
-- Grafana "Launch-week outcomes" row must use the same absolute range.
--
-- One row per person who had a session in the window. Sources and limits:
-- * sessions: first and last use per session only, so "active days" counts
--   the days a session started or was last used (a lower bound).
-- * approved_plans / progress_log: every approved plan and applied progress
--   report, with its time. These cover the TUI form path and the agent path.
-- * agent_conversations: per session, the last 6 agent exchanges with a
--   summary built by our code (never model text), and the final phase.
--   phase = 'review' means a proposal was shown and never confirmed.
--   Questions typed into the TUI forms leave no row here.
-- * pending_approvals is not used: rows are deleted on confirm and on
--   expiry, so it keeps no history.

BEGIN READ ONLY;

WITH win AS (
    SELECT timestamptz '2026-12-03 00:00:00+00' AS s,
           timestamptz '2026-12-10 00:00:00+00' AS e
),
win_sessions AS (
    SELECT s.*
    FROM sessions s, win
    WHERE s.last_used_at >= win.s AND s.created_at < win.e
),
people AS (
    SELECT DISTINCT user_id FROM win_sessions
),
activity_days AS (
    SELECT user_id, (created_at AT TIME ZONE 'UTC')::date AS day
    FROM win_sessions, win WHERE created_at >= win.s
    UNION
    SELECT user_id, (last_used_at AT TIME ZONE 'UTC')::date
    FROM win_sessions, win WHERE last_used_at < win.e
    UNION
    SELECT user_id, (saved_at AT TIME ZONE 'UTC')::date
    FROM approved_plans, win WHERE saved_at >= win.s AND saved_at < win.e
    UNION
    SELECT user_id, (recorded_at AT TIME ZONE 'UTC')::date
    FROM progress_log, win WHERE recorded_at >= win.s AND recorded_at < win.e
),
conns AS (
    SELECT user_id,
           count(*) FILTER (WHERE status = 'active') AS providers_active,
           string_agg(provider || ':' || status, ' ' ORDER BY provider) AS providers
    FROM provider_connections
    GROUP BY user_id
),
plans AS (
    SELECT user_id, count(*) AS plans_approved,
           count(DISTINCT (saved_at AT TIME ZONE 'UTC')::date) AS plan_days
    FROM approved_plans, win
    WHERE saved_at >= win.s AND saved_at < win.e
    GROUP BY user_id
),
progress AS (
    SELECT user_id,
           count(*) FILTER (WHERE applied) AS progress_applied,
           count(*) FILTER (WHERE NOT applied) AS progress_not_applied
    FROM progress_log, win
    WHERE recorded_at >= win.s AND recorded_at < win.e
    GROUP BY user_id
),
exchanges AS (
    SELECT ws.user_id, h ->> 'summary' AS summary
    FROM win_sessions ws
    JOIN agent_conversations ac ON ac.session_id = ws.id
    CROSS JOIN LATERAL jsonb_array_elements(
        coalesce(ac.document -> 'history', '[]'::jsonb)) AS h
),
agent AS (
    SELECT user_id,
           count(*) AS agent_exchanges,
           -- One exchange can hold several tool calls ("Looked up ... Previewed
           -- progress ..."), so match anywhere; the columns may overlap.
           count(*) FILTER (WHERE summary LIKE '%Previewed focus day for%') AS fd_previews,
           count(*) FILTER (WHERE summary LIKE '%Previewed progress for%') AS progress_previews,
           count(*) FILTER (WHERE summary LIKE '%Looked up status of % (answered).%') AS status_answered,
           count(*) FILTER (WHERE summary LIKE '%Looked up status of % (no approved plan).%') AS status_no_plan,
           count(*) FILTER (WHERE summary LIKE '%Looked up an issue status (ambiguous%') AS status_ambiguous,
           count(*) FILTER (WHERE summary LIKE '%Looked up an issue status (unavailable).%') AS status_unavailable,
           count(*) FILTER (WHERE summary LIKE '%Request did not complete.%'
                              OR summary LIKE '%A tool call was rejected.%') AS agent_failed,
           count(*) FILTER (WHERE summary IN ('Asked the user to clarify.',
                                              'Replied without using a tool.',
                                              'Declined the request.')) AS agent_no_action,
           -- Summaries are built by our code from IDs and dates, never model
           -- text or titles; listed for a check by hand.
           string_agg(summary, ' | ') AS summaries
    FROM exchanges
    GROUP BY user_id
),
left_in_review AS (
    SELECT ws.user_id,
           count(*) FILTER (WHERE ac.document -> 'result' -> 'proposal' ? 'plan') AS fd_left_unconfirmed,
           count(*) FILTER (WHERE ac.document -> 'result' -> 'proposal' ? 'actions') AS progress_left_unconfirmed
    FROM win_sessions ws
    JOIN agent_conversations ac ON ac.session_id = ws.id
    WHERE ac.document ->> 'phase' = 'review'
    GROUP BY ws.user_id
),
sess AS (
    SELECT user_id, count(*) AS sessions_in_window FROM win_sessions GROUP BY user_id
)
SELECT
    u.display_name,                       -- tag the cohort (team 4 / 7 / 3 / grader), then redact
    u.id AS user_id,
    (u.created_at >= win.s) AS new_this_week,
    sess.sessions_in_window,
    (SELECT count(*) FROM activity_days a WHERE a.user_id = u.id) AS active_days,
    (SELECT string_agg(a.day::text, ' ' ORDER BY a.day) FROM activity_days a WHERE a.user_id = u.id) AS days,
    coalesce(conns.providers_active, 0) AS providers_active,
    conns.providers,
    coalesce(agent.fd_previews, 0) AS fd_agent_previews,
    coalesce(lr.fd_left_unconfirmed, 0) AS fd_left_unconfirmed,
    coalesce(plans.plans_approved, 0) AS plans_approved,
    coalesce(plans.plan_days, 0) AS plan_days,
    coalesce(agent.progress_previews, 0) AS progress_agent_previews,
    coalesce(lr.progress_left_unconfirmed, 0) AS progress_left_unconfirmed,
    coalesce(progress.progress_applied, 0) AS progress_applied,
    coalesce(progress.progress_not_applied, 0) AS progress_not_applied,
    coalesce(agent.status_answered, 0) AS status_answered,
    coalesce(agent.status_no_plan, 0) AS status_no_plan,
    coalesce(agent.status_ambiguous, 0) AS status_ambiguous,
    coalesce(agent.status_unavailable, 0) AS status_unavailable,
    coalesce(agent.agent_exchanges, 0) AS agent_exchanges,
    coalesce(agent.agent_failed, 0) AS agent_failed,
    coalesce(agent.agent_no_action, 0) AS agent_no_action,
    agent.summaries
FROM people p
JOIN users u ON u.id = p.user_id
CROSS JOIN win
LEFT JOIN sess ON sess.user_id = u.id
LEFT JOIN conns ON conns.user_id = u.id
LEFT JOIN plans ON plans.user_id = u.id
LEFT JOIN progress ON progress.user_id = u.id
LEFT JOIN agent ON agent.user_id = u.id
LEFT JOIN left_in_review lr ON lr.user_id = u.id
ORDER BY u.display_name;

ROLLBACK;
