import unittest
from unittest.mock import Mock

from ccc.receipt import Unavailable, find


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.rpc = Mock()

    def check(self, expected, *, nonce="abc", previous="old",
              thread="thread-1", items=None, old="old"):
        if items is None:
            items = [{"type": "userMessage", "clientId": "abc"}]
        self.rpc.call.reset_mock()
        self.rpc.call.side_effect = [
            {"thread": {"id": thread}},
            {"data": [{"id": "new", "items": items}, {"id": old}]},
        ]
        self.assertEqual(find(self.rpc, "thread-1", nonce, previous), expected)
        methods = [call.args[0] for call in self.rpc.call.call_args_list]
        if not nonce:
            self.assertEqual(methods,[])
            return
        self.assertTrue(methods)
        self.assertEqual(methods[0], "thread/read")
        self.assertTrue(all(method in {"thread/read", "thread/turns/list"}
                            for method in methods))
        if expected is not None:
            self.assertEqual(methods, ["thread/read", "thread/turns/list"])

    def test_exact_receipt(self):
        self.check("new")

    def test_empty_previous_is_optional(self):
        self.check("new", previous="")

    def test_wrong_thread(self):
        self.check(None, thread="other-thread")

    def test_wrong_previous(self):
        self.check(None, old="different")

    def test_wrong_nonce(self):
        self.check(None, nonce="ABC")

    def test_empty_nonce(self):
        self.check(None, nonce="", items=[{"type": "userMessage", "clientId": ""}])

    def test_multiple_user_messages(self):
        self.check(None, items=[
            {"type": "userMessage", "clientId": "abc"},
            {"type": "userMessage", "clientId": "other"},
        ])
        self.check(None, items=[
            {"type": "userMessage", "clientId": "abc"},
            {"type": "userMessage", "clientId": "abc"},
        ])

    def test_text_without_client_id(self):
        self.check(None, items=[{"type": "userMessage", "content": [
            {"type": "text", "text": "abc"},
        ]}])

    def test_non_user_item_cannot_supply_receipt(self):
        self.check(None, items=[{"type": "agentMessage", "clientId": "abc"}])

    def test_matching_receipt_survives_later_manual_turn_and_page_boundary(self):
        self.rpc.call.side_effect=[
            {"thread":{"id":"thread-1"}},
            {"data":[{"id":"manual","items":[]},{"id":"ours","items":[
                {"type":"userMessage","clientId":"abc"}]}],"nextCursor":"page-two"},
            {"data":[{"id":"old"}]},
        ]
        self.assertEqual(find(self.rpc,"thread-1","abc","old",strict=True),"ours")
        self.assertEqual(self.rpc.call.call_args.args[1]["cursor"],"page-two")

    def test_partial_read_cannot_prove_predecessor_or_delivery(self):
        self.rpc.call.side_effect=[
            {"thread":{"id":"thread-1"}},
            {"data":[{"id":"ours","items":[{"type":"userMessage","clientId":"abc"}]}]},
        ]
        with self.assertRaises(Unavailable):
            find(self.rpc,"thread-1","abc","old",strict=True)

    def test_repeated_cursor_cannot_release_reservation(self):
        self.rpc.call.side_effect=[
            {"thread":{"id":"thread-1"}},
            {"data":[{"id":"new","items":[]}],"nextCursor":"repeat"},
            {"data":[{"id":"newer","items":[]}],"nextCursor":"repeat"},
        ]
        with self.assertRaises(Unavailable):
            find(self.rpc,"thread-1","abc","old",strict=True)


if __name__ == "__main__":
    unittest.main()
