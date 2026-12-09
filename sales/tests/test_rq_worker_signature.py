"""2.59.5：DjangoSimpleWorker.perform_job 要跟實際安裝的 rq 呼叫方式相容。

rq 3 的 SimpleWorker.execute_job 呼叫 self.perform_job(job, queue, execution)；
2.59.4 的覆寫只收 (job, queue)，每個 job 都丟 TypeError，worker 結束重啟。
這裡不把父類別換成自訂簽章的 lambda，而是用 autospec 保留 rq 真正的簽章，並走 rq 自己的 execute_job。
"""

import inspect
from unittest import mock

from django.test import SimpleTestCase
from rq.worker import SimpleWorker

from sales.rq_worker import DjangoSimpleWorker


def parent_positional_params():
    params = list(inspect.signature(SimpleWorker.perform_job).parameters.values())[1:]  # 去掉 self
    return [p.name for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]


class PerformJobSignatureTests(SimpleTestCase):
    def patched(self):
        calls = mock.Mock()
        parent = mock.create_autospec(SimpleWorker.perform_job, return_value=True)
        calls.attach_mock(parent, "parent")
        return calls, mock.patch("sales.rq_worker.close_old_connections", calls.close), mock.patch.object(
            SimpleWorker, "perform_job", parent
        )

    def test_accepts_every_argument_the_installed_rq_passes(self):
        names = parent_positional_params()
        args = [f"<{name}>" for name in names]
        override = inspect.signature(DjangoSimpleWorker.perform_job)
        # 先用簽章比對：rq 傳得進父類別的位置參數，覆寫也必須收得下。
        override.bind(object(), *args)

        worker = object.__new__(DjangoSimpleWorker)
        calls, patch_close, patch_parent = self.patched()
        with patch_close, patch_parent:
            result = worker.perform_job(*args)
        self.assertIs(result, True)
        self.assertEqual(
            calls.mock_calls,
            [mock.call.close(), mock.call.parent(worker, *args), mock.call.close()],
        )

    def test_rq_execute_job_reaches_perform_job_with_its_own_arguments(self):
        # 走 rq 實際的 SimpleWorker.execute_job（rq 3：perform_job(job, queue, execution)）。
        worker = object.__new__(DjangoSimpleWorker)
        execution = object()
        calls, patch_close, patch_parent = self.patched()
        with patch_close, patch_parent, mock.patch.object(
            DjangoSimpleWorker, "prepare_execution", return_value=execution, create=True
        ), mock.patch.object(DjangoSimpleWorker, "set_state"):
            worker.execute_job("job", "queue")
        self.assertEqual(calls.mock_calls[0], mock.call.close())
        self.assertEqual(calls.mock_calls[-1], mock.call.close())
        self.assertEqual(len(calls.mock_calls), 3)
        forwarded = calls.mock_calls[1]
        self.assertEqual(forwarded[0], "parent")
        self.assertEqual(forwarded.args[:3], (worker, "job", "queue"))
        if "execution" in parent_positional_params():
            self.assertEqual(forwarded.args, (worker, "job", "queue", execution))
