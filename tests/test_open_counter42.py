import threading
import time
import unittest

from ccc.engine import Engine
from ccc.rpc import Rpc


class OpeningCounter42Tests(unittest.TestCase):
    def test_rpc_waits_for_late_usage_notification(self):
        rpc=Rpc().for_scheduler()
        rpc._notice({
            "method":"thread/tokenUsage/updated",
            "params":{"threadId":"ephemeral-thread","turnId":"pulse-turn",
                      "tokenUsage":{"total":{"totalTokens":300}}},
        })

        def publish():
            time.sleep(0.03)
            rpc._notice({
                "method":"thread/tokenUsage/updated",
                "params":{"threadId":"ephemeral-thread","turnId":"pulse-turn",
                          "tokenUsage":{"total":{"totalTokens":345}}},
            })

        sender=threading.Thread(target=publish)
        sender.start()
        try:
            self.assertEqual(rpc.wait_token_total("ephemeral-thread","pulse-turn",timeout=1,quiet=0.1),345)
        finally:
            sender.join(timeout=1)

    def test_rpc_usage_is_scoped_to_exact_thread_and_turn(self):
        rpc=Rpc().for_scheduler()
        rpc._notice({
            "method":"thread/tokenUsage/updated",
            "params":{"threadId":"other-thread","turnId":"pulse-turn",
                      "tokenUsage":{"total":{"totalTokens":345}}},
        })
        self.assertIsNone(rpc.wait_token_total("ephemeral-thread","pulse-turn",timeout=0))
        self.assertIsNone(rpc.wait_token_total("other-thread","other-turn",timeout=0))

    def test_engine_prefers_bounded_waiter(self):
        class Probe:
            def __init__(self):
                self.waited=None

            def token_total(self,thread,turn):
                return None

            def wait_token_total(self,thread,turn,timeout):
                self.waited=(thread,turn,timeout)
                return 789

        probe=Probe()
        engine=Engine.__new__(Engine)
        self.assertEqual(engine._opening_counts(probe,"ephemeral-thread","pulse-turn"),{"total":789})
        self.assertEqual(probe.waited,("ephemeral-thread","pulse-turn",5))


if __name__=="__main__":
    unittest.main()
