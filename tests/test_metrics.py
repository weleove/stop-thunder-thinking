import json
import tempfile
import unittest
from pathlib import Path

import benchmark
import guard


class EvaluationTests(unittest.TestCase):
    def compare(self, rows):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home, "activity.csv")
            path.write_text("pair,variant,waste,reads,tokens,seconds,accepted,regression\n"+rows, encoding="utf8")
            return benchmark.compare(path)

    def test_compare_requires_valid_pairs(self):
        with self.assertRaises(ValueError):
            self.compare("a,v2,1,2,3,4,1,0\n")
        with self.assertRaises(ValueError):
            self.compare("a,v2,1,2,3,4,1,0\na,v2,1,2,3,4,1,0\n")
        with self.assertRaises(ValueError):
            self.compare("a,baseline,1,2,3,nan,1,0\na,v2,1,2,3,4,1,0\n")

    def test_failed_fast_run_is_not_a_time_win(self):
        result = self.compare("a,baseline,8,7,100,50,1,0\na,v2,0,0,10,1,0,0\n")
        self.assertIsNone(result["reductions_pct"]["seconds"])
        self.assertEqual(result["lost_or_regressed"], ["a"])
        self.assertFalse(result["quality_improved"])

    def test_numeric_metrics(self):
        result = self.compare("a,baseline,10,10,100,100,1,0\na,v2,4,2,60,70,1,0\n"
                              "b,baseline,1,1,30,100,0,0\nb,v2,0,0,20,60,1,0\n")
        self.assertTrue(all(result["reached"].values()))
        self.assertTrue(result["quality_improved"])
        self.assertEqual(result["comparable"], 1)
        self.assertEqual(result["input_tokens_saved"], 40)
        self.assertEqual(result["acceptance_pct"], {"baseline": 50, "v2": 100})

    def test_unified_exec_header(self):
        text = "Chunk ID: abc\nWall time: 1.23 seconds\nProcess exited with code 2\nOriginal token count: 9\nOutput:\nfail"
        self.assertEqual(guard.result(text), ("fail", 2))

    def test_real_files_fast_cache_respects_change_and_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder, "state"))
            def send(kind, file="a", output="x"):
                event = dict(session_id="s", turn_id="t", cwd=folder, prompt="[快修] 修改样式", hook_event_name=kind,
                             tool_name="Bash", tool_input={"command": "cat "+file+".py"}, tool_response=output)
                return guard.handle(event, db, 100)
            send("UserPromptSubmit")
            for filename in ("a", "b"):
                Path(folder, filename+".py").write_text("x")
                send("PostToolUse", filename)
            self.assertIn("deny", json.dumps(send("PreToolUse", "a")))
            self.assertIsNone(send("PreToolUse", "a"))
            Path(folder, "b.py").write_text("changed")
            self.assertIsNone(send("PreToolUse", "b"))

    def test_worker_does_not_expose_source_through_prompt(self):
        with tempfile.TemporaryDirectory() as folder:
            event = dict(session_id="s", turn_id="t", cwd=folder, prompt="修复接口", hook_event_name="UserPromptSubmit")
            guard.handle(event, folder, 1)
            event.update(hook_event_name="PreToolUse", tool_name="Bash", _worker=True,
                         tool_input={"command": "cat a.py"}, cwd=str(Path(folder).parent))
            self.assertIsNone(guard.handle(event, folder, 2))

