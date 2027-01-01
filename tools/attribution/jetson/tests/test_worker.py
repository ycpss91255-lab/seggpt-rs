import json
import unittest
import weakref

from unittest.mock import patch

from tools.attribution.jetson import worker


class WorkerTest(unittest.TestCase):
    def test_cuda_options_follow_rust_for_large_graphs(self):
        self.assertEqual(worker.providers("cuda", 8), [
            ("CUDAExecutionProvider", {
                "use_tf32": "0", "arena_extend_strategy": "kSameAsRequested",
                "cudnn_conv_algo_search": "HEURISTIC", "cudnn_conv_use_max_workspace": "0",
                "gpu_mem_limit": str(15 * 1024**3),
            }),
        ])
        self.assertEqual(worker.providers("tensorrt", 1)[0], (
            "TensorrtExecutionProvider", {"trt_fp16_enable": "False"},
        ))

    def test_tf32_only_changes_the_cuda_flag_and_cpu_uses_no_gpu_provider(self):
        for n in (1, 8):
            name, options = worker.providers("cuda-tf32", n)[0]
            self.assertEqual((name, options), ("CUDAExecutionProvider", {
                **worker.providers("cuda", n)[0][1], "use_tf32": "1"}))
        self.assertEqual(worker.providers("cpu", 2), [("CPUExecutionProvider", {})])

    def test_cpu_sessions_allow_cpu_nodes_and_take_an_explicit_thread_count(self):
        self.assertEqual(worker.session_settings("cpu", {"I48_THREADS": "10"}), (False, 10))
        self.assertEqual(worker.session_settings("cuda", {}), (True, None))
        with self.assertRaises(ValueError):
            worker.session_settings("cpu", {"I48_THREADS": "0"})

    def test_phase_rows_include_page_faults_only_when_requested(self):
        self.assertEqual(worker.phases([0, 1, 3, 6]), {
            "preprocess_ms": 1000, "session_ms": 2000, "postprocess_ms": 3000})
        self.assertEqual(worker.phases([0, 1, 3, 6], [5, 15, 15, 18])["minor_faults"], [10, 0, 3])

    def test_stage_events_carry_the_step_name(self):
        with patch("builtins.print") as output:
            try:
                worker.event("stage", name="decode")
            except TypeError as error:
                self.fail(error)
        row = json.loads(output.call_args.args[0].removeprefix("I35 "))
        self.assertEqual((row["event"], row["name"]), ("stage", "decode"))
        self.assertGreater(row["VmRSS"], 0)

    def test_memory_rows_split_resident_pages_by_source(self):
        status = "Name:\tx\nVmHWM:\t 90 kB\nVmRSS:\t 70 kB\nRssAnon:\t 20 kB\nRssFile:\t 50 kB\n"
        self.assertEqual(worker.memory(status), {"VmHWM": 90, "VmRSS": 70, "RssAnon": 20, "RssFile": 50})

    def test_previous_outputs_are_released_before_the_timer_starts(self):
        class Output:
            pass

        alive = []
        state = {"prediction": Output(), "mask": Output()}
        previous = [weakref.ref(value) for value in state.values()]
        ticks = iter(range(4))

        def mark():
            alive.append([reference() is not None for reference in previous])
            return next(ticks)

        times = worker.step(state, lambda: 1, lambda inputs: inputs + 1, lambda prediction: prediction + 1, mark)
        self.assertEqual(alive, [[False, False]] * 4)
        self.assertEqual((times, state), ([0, 1, 2, 3], {"prediction": 2, "mask": 3}))

    def test_conversion_time_is_reported_separately_from_the_session(self):
        ticks = iter((1, 3))

        class Value:
            def numpy(self):
                return "array"

        spent = []
        run = worker.convert(lambda inputs: [Value()], spent.append, lambda: next(ticks))
        self.assertEqual((run("inputs"), spent), ("array", [2000]))

    def test_n8_can_use_a_shared_larger_arena_when_the_desktop_limit_fails(self):
        with patch.dict("os.environ", {"I35_N8_ARENA_BYTES": str(24 * 1024**3)}):
            self.assertEqual(worker.providers("cuda", 8)[0][1]["gpu_mem_limit"], str(24 * 1024**3))
            self.assertNotIn("gpu_mem_limit", worker.providers("cuda", 4)[0][1])

    def test_warm_measurements_exclude_first_five(self):
        calls = iter(range(200))
        rows = []
        worker.measure("warm", lambda: next(calls), rows.append)
        self.assertEqual(rows, list(range(5, 105)))

    def test_diagnostics_record_thirty_samples_after_warmup(self):
        calls = iter(range(200))
        rows = []
        worker.measure("diagnostic", lambda: next(calls), rows.append)
        self.assertEqual(rows, list(range(5, 35)))

    def test_long_runs_record_one_thousand_samples_after_warmup(self):
        calls = iter(range(2000))
        rows = []
        worker.measure("long", lambda: next(calls), rows.append)
        self.assertEqual(rows, list(range(5, 1005)))

    def test_collections_are_attached_to_the_inference_they_interrupt(self):
        ticks = iter((1.0, 1.002, 5.0, 5.001))
        log = worker.Collections(lambda: next(ticks))
        log("start", {"generation": 0})
        log("stop", {"generation": 0})
        self.assertEqual([[generation, round(spent, 6)] for generation, spent in log.take()], [[0, 2.0]])
        self.assertEqual(log.take(), [])
        log("start", {"generation": 2})
        log("stop", {"generation": 2})
        self.assertEqual(log.take()[0][0], 2)

    def test_cold_measures_first_call(self):
        calls = iter(range(10))
        rows = []
        worker.measure("cold", lambda: next(calls), rows.append)
        self.assertEqual(rows, [0])
