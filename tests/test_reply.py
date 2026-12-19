import inspect
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import reply

OWN = "1"
MSG = "hello"
# Parameter names of the real poll function, captured before any test swaps in a mock.
POLL_SIGNATURE = inspect.signature(reply.respond_to_mentions)


def user(name, uid):
    return NS(screen_name=name, id_str=uid)


def mention(i, name="target"):
    return NS(id=i, user=user(name, "99" if name == "target" else "5"), created_at="t")


class FakeApi:
    def __init__(self, timeline, search=()):
        self.timeline = timeline
        self.search = list(search)
        self.posted = []
        self.timeline_calls = []

    def mentions_timeline(self, count, since_id=None):
        self.timeline_calls.append((count, since_id))
        items = [m for m in self.timeline if since_id is None or m.id > since_id]
        return sorted(items, key=lambda m: m.id, reverse=True)[:count]

    def search_tweets(self, **kw):
        return self.search

    def update_status(self, **kw):
        self.posted.append(kw)


class RespondTests(unittest.TestCase):
    def run_poll(self, api, state=None):
        with mock.patch.object(reply.time, "sleep"):
            reply.respond_to_mentions(api, "target", MSG, OWN, state)

    def test_third_party_copy_does_not_suppress_reply(self):
        fake = NS(in_reply_to_status_id=100, full_text=f"@target {MSG}", user=user("evil", "666"))
        api = FakeApi([mention(100)], [fake])
        self.run_poll(api)
        self.assertEqual(len(api.posted), 1)

    def test_own_reply_suppresses(self):
        own = NS(in_reply_to_status_id=100, full_text=f"@target {MSG}", user=user("me", OWN))
        api = FakeApi([mention(100)], [own])
        self.run_poll(api)
        self.assertEqual(api.posted, [])

    def test_burst_does_not_hide_target_mention(self):
        api = FakeApi([mention(100)] + [mention(i, "spam") for i in range(101, 106)])
        state = {}
        self.run_poll(api, state)
        self.assertEqual(len(api.posted), 1)

    def test_cursor_advances_and_failed_mention_is_retried(self):
        api = FakeApi([mention(100)])
        state = {}
        api.update_status = mock.Mock(side_effect=RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            self.run_poll(api, state)
        self.assertNotIn("since_id", state)
        api.update_status = lambda **kw: api.posted.append(kw)
        self.run_poll(api, state)
        self.assertEqual(len(api.posted), 1)
        self.assertEqual(state["since_id"], 100)
        self.run_poll(api, state)
        self.assertEqual(api.timeline_calls[-1], (reply.MENTIONS_PER_POLL, 100))

    def test_first_poll_asks_for_a_full_page_without_a_cursor(self):
        api = FakeApi([])
        self.run_poll(api)
        self.assertEqual(api.timeline_calls, [(200, None)])

    def test_target_is_matched_by_case_insensitive_equality_not_substring(self):
        api = FakeApi([mention(100, "Target"), mention(101, "targeted"), mention(102, "mytarget")])
        self.run_poll(api)
        self.assertEqual([p["in_reply_to_status_id"] for p in api.posted], [100])
        self.assertEqual(api.posted[0]["status"], f"@Target {MSG}")

    def test_reply_is_threaded_under_the_mention(self):
        api = FakeApi([mention(100)])
        self.run_poll(api)
        self.assertEqual(api.posted[0]["status"], f"@target {MSG}")
        self.assertEqual(api.posted[0]["in_reply_to_status_id"], 100)

    def poll_recording_events(self):
        """One poll that answers one mention; returns the wait and the post in the order they happened."""
        api = FakeApi([mention(100)])
        events = []
        api.update_status = lambda **kw: events.append("post")
        with mock.patch.object(reply.time, "sleep", side_effect=events.append):
            reply.respond_to_mentions(api, "target", MSG, OWN, {})
        return events

    def test_reply_goes_out_after_a_random_wait_of_60_to_120_seconds(self):
        waits = []
        for _ in range(40):
            events = self.poll_recording_events()
            self.assertEqual(len(events), 2, events)
            wait, posted = events
            self.assertEqual(posted, "post")
            self.assertTrue(60 <= wait <= 120, wait)
            waits.append(wait)
        self.assertGreater(len(set(waits)), 1, "the wait must be random")


class StopLoop(BaseException):
    """Ends a main() run that would otherwise loop forever; like KeyboardInterrupt it is not an Exception."""


class MainWiringTests(unittest.TestCase):
    def test_every_poll_gets_the_authenticated_account_id_and_one_shared_state_dict(self):
        api = mock.MagicMock()
        api.verify_credentials.return_value = NS(id_str=OWN)
        config = {"TARGET_USER": "target", "REPLY_MESSAGE": MSG}
        polls = mock.Mock(side_effect=[None, None, KeyboardInterrupt()])
        with (
            mock.patch.object(reply, "load_config", return_value=config),
            mock.patch.object(reply, "build_api", return_value=api),
            mock.patch.object(reply, "respond_to_mentions", polls),
            mock.patch.object(reply.time, "sleep", side_effect=[None, None, None, StopLoop()]),
            self.assertRaises(KeyboardInterrupt),
        ):
            reply.main()
        bound = [POLL_SIGNATURE.bind(*c.args, **c.kwargs).arguments for c in polls.call_args_list]
        self.assertEqual([b["own_id"] for b in bound], [OWN] * 3)
        self.assertIsInstance(bound[0]["state"], dict)
        self.assertEqual(len({id(b["state"]) for b in bound}), 1)


if __name__ == "__main__":
    unittest.main()
