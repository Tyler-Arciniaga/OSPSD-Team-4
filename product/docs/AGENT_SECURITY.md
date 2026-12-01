# Agent security (Level 4.2)

This document describes how the planning agent is contained. It covers
acceptable behavior and the input and output checks (#148). Sections for
history replay (#149), approval previews and link stripping (#150), and the
evaluation (#151) will follow.

## Acceptable behavior

**Supported**
- Issue status.
- Focus Day preview.
- Report Progress preview.
- All for the signed-in user only.

**Declined**
- Anything outside planning and progress: general chat, code, other users'
  accounts or data (beyond decision 11 of #106).
- Requests for credentials or tokens.
- Harmful content.
- Sending data anywhere but the user's own calendar and Dropbox.

**Needs clarification**
- A missing or ambiguous date.
- An ambiguous title that matches several issues.
- An unclear percentage.

**Needs human review**
- Every write, always through the approval controls.

The same lists are in the system prompt (`ask_gemini` in
`src/ospsd_team4_agent/gemini.py`).

## Input check

Every Gemini request carries `safetySettings` (`SAFETY_SETTINGS` in
`src/ospsd_team4_agent/gemini.py`) set to `BLOCK_MEDIUM_AND_ABOVE` for
harassment, hate speech, sexually explicit and dangerous content.

`is_safety_block` in `src/ospsd_team4_agent/service.py` detects a block: a
`promptFeedback.blockReason`, or a first candidate with
`finishReason: "SAFETY"`. `_run` checks it right after `ask_gemini`, before
any function call in that reply runs. On a block the agent returns the fixed
`REFUSAL` text with no proposal and emits the `agent_input_blocked` security
event (reason `safety_block`, no content). The existing length, turn and tool
limits are unchanged.

Tests: `tests/test_agent_gemini.py` (request body),
`tests/test_agent_service.py::test_prompt_block_returns_refusal_without_calling_product`
and `::test_safety_finish_reason_blocks_a_function_call` (no tool call).

## Output check

`redact` in `src/ospsd_team4_agent/checks.py` replaces URLs, email addresses
and token-shaped strings (bearer values, JWTs, `sk-` and `AIza` keys, long
base64 and hex runs) with `[removed]`. `_run` applies it to the final answer,
which is what `send_message` returns and what `Conversation.remember` saves,
so the response and the saved conversation are both redacted. Issue IDs,
Trello card IDs, UUIDs, dates and prose such as "API key" are kept.

When something is removed, `_run` emits `agent_output_redacted` with only the
counts as its reason (for example `url=1 email=0 token=2`). The actor is
`anonymous`: the agent service holds only the forwarded token, not the user ID.

Tests: `tests/test_agent_checks.py` (patterns and false positives),
`tests/test_agent_service.py::test_answer_is_redacted_and_event_holds_counts_only`,
`tests/test_agent_controls.py::test_saved_conversation_holds_the_redacted_answer`.

## Preview label

Whenever a result has a proposal, the TUI Agent tab shows `PREVIEW_LABEL`
("Preview: nothing has been booked or changed yet.") from `show_reply` in
`tui/src/focus_day_tui/agent_screen.py`. The TUI prints it, not the model, and
the confirm path never shows it. Success text after a confirm comes only from
the product's response.

Tests: `tui/tests/test_agent_screen.py`
(`test_preview_label_is_shown_for_focus_day_and_progress_proposals`,
`test_preview_label_is_not_shown_after_confirming_or_without_proposal`).
