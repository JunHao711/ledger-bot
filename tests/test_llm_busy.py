"""When the AI service is busy (HTTP 429) or down: retry a couple of times, and tell the user the truth instead of
"I couldn't find any expense info". The real client is replaced by a scripted fake; nothing goes to the internet."""
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import openai

from bot import expenses
from core import llm


def error(cls, status):
    request = httpx.Request("POST", "http://fake")
    return cls("fake", response=httpx.Response(status, request=request), body=None)


def answer(payload):
    response = MagicMock()
    response.choices[0].message.content = payload if isinstance(payload, str) else json.dumps(payload)
    response.usage.prompt_tokens, response.usage.completion_tokens, response.usage.total_tokens = 10, 5, 15
    return response


CHAT = {"intent": "chat", "chat_reply": "hello"}


class Retries(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        patcher = patch.object(llm.time, "sleep", side_effect=self.sleeps.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def use(self, *steps):
        self.create = MagicMock(side_effect=list(steps))
        client = MagicMock()
        client.chat.completions.create = self.create
        patcher = patch.object(llm, "client", client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_busy_service_is_retried_and_the_answer_is_used(self):
        self.use(error(openai.RateLimitError, 429), error(openai.RateLimitError, 429), answer(CHAT))
        parsed, usage = llm.parse_expense("hi")
        self.assertEqual(parsed["intent"], "chat")
        self.assertEqual(self.create.call_count, 3)
        self.assertEqual(self.sleeps, [1, 3])                                  # short pauses, not a long hang

    def test_a_retry_is_logged_as_a_warning_and_the_raw_answer_is_not(self):
        self.use(error(openai.RateLimitError, 429), answer(CHAT))
        with self.assertLogs("core.llm", "WARNING") as logs:
            llm.parse_expense("hi")
        self.assertEqual(len(logs.records), 1)
        self.assertIn("retrying", logs.output[0])
        self.assertNotIn("hello", logs.output[0])                              # the AI answer is logged at DEBUG only

    def test_it_gives_up_after_three_attempts_and_says_the_service_is_unavailable(self):
        self.use(*[error(openai.RateLimitError, 429)] * 3)
        with self.assertRaises(llm.LLMUnavailable):
            llm.parse_expense("hi")
        self.assertEqual(self.create.call_count, 3)

    def test_server_errors_and_network_blips_are_retried_too(self):
        request = httpx.Request("POST", "http://fake")
        self.use(error(openai.InternalServerError, 503), openai.APIConnectionError(request=request), answer(CHAT))
        self.assertEqual(llm.parse_expense("hi")[0]["intent"], "chat")

    def test_a_wrong_key_or_no_credit_is_not_retried(self):
        for cls, status in ((openai.AuthenticationError, 401), (openai.APIStatusError, 402)):
            self.use(error(cls, status))
            with self.assertRaises(llm.LLMUnavailable):
                llm.parse_expense("hi")
            self.assertEqual(self.create.call_count, 1, cls)                    # would fail again: do not wait
        self.assertEqual(self.sleeps, [])

    def test_an_answer_that_is_not_json_is_still_just_nothing_found(self):
        self.use(answer("sorry, I cannot help"))
        self.assertEqual(llm.parse_expense("hi"), (None, None))                 # unchanged: an AI answer, not an outage
        self.assertEqual(self.create.call_count, 1)

    def test_the_monthly_advice_is_retried_and_is_none_when_the_service_stays_down(self):
        summary = {"grand_total": 100, "days_logged": 2, "avg_daily": 50, "total_breakfast": 0, "total_lunch": 0,
                   "total_dinner": 0, "total_other": 100, "most_expensive_day": {"date": "2026-03-01", "total": 60},
                   "other_categories": [], "month_over_month": None, "busiest_weekday": None}
        self.use(error(openai.RateLimitError, 429), answer("spend less"))
        self.assertEqual(llm.get_financial_insight(summary), "spend less")
        self.use(*[error(openai.RateLimitError, 429)] * 3)
        self.assertIsNone(llm.get_financial_insight(summary))


class WhatTheUserSees(unittest.IsolatedAsyncioTestCase):
    def update(self, text):
        update = MagicMock()
        update.effective_user.id = 1
        update.message.text = text
        update.message.reply_text = AsyncMock()
        return update, MagicMock()

    async def test_a_busy_ai_is_explained_not_blamed_on_the_message(self):
        update, context = self.update("lunch 8")
        with patch.object(expenses, "is_approved", return_value=True), \
             patch.object(expenses, "parse_expense", side_effect=llm.LLMUnavailable("429")):
            await expenses.handle_message(update, context)
        texts = [c.args[0] for c in update.message.reply_text.call_args_list]
        self.assertEqual(texts[-1], expenses.AI_BUSY_TEXT)
        self.assertIn("busy", texts[-1])
        self.assertNotIn("couldn't find", " ".join(texts))

    async def test_an_answer_with_nothing_in_it_still_gets_the_old_hint(self):
        update, context = self.update("blah")
        with patch.object(expenses, "is_approved", return_value=True), \
             patch.object(expenses, "parse_expense", return_value=(None, None)):
            await expenses.handle_message(update, context)
        self.assertIn("couldn't find", update.message.reply_text.call_args_list[-1].args[0])

    async def test_a_month_summary_says_when_the_advice_is_missing(self):
        processing = MagicMock()
        processing.edit_text = AsyncMock()
        update, context = self.update("july summary")
        update.message.reply_text = AsyncMock(return_value=processing)
        summary = {"error": None, "month": "2026-07", "grand_total": 5.0, "total_breakfast": 0, "total_lunch": 5.0,
                   "total_dinner": 0, "total_other": 0, "days_logged": 1, "avg_daily": 5.0,
                   "most_expensive_day": {"date": "2026-07-01", "total": 5.0}, "other_categories": [],
                   "other_remainder": None, "unaccounted_other": 0.0, "meal_top": {"breakfast": [], "lunch": [], "dinner": []},
                   "weekday_avg": {i: 0.0 for i in range(7)}, "busiest_weekday": None, "month_over_month": None}
        with patch.object(expenses, "is_approved", return_value=True), \
             patch.object(expenses, "parse_expense", return_value=({"intent": "monthly_query", "month": "2026-07"}, None)), \
             patch.object(expenses.store, "month_summary", return_value=summary), \
             patch.object(expenses.llm, "get_financial_insight", return_value=None):
            await expenses.handle_message(update, context)
        self.assertIn("advice is unavailable", processing.edit_text.call_args.args[0])
