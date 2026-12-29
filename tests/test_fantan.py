from test_translate import Case, Model, block, prose, read_json, write_json


class Reading(Case):
    def test_scope_and_conflict(self):
        self.source(block(1, "bank " + prose(4900)), block(2, "bank flange " + prose(500)),
                    block(3, "distant", "heading", 1))
        path = self.book / "02_source" / "02_blocks.json"
        write_json(path, {**read_json(path), "mode": "epub"})
        trial = Model()
        self.glossary(trial, trial=True)
        self.assertNotIn("distant", str(trial.calls))
        replies = iter(["银行", "岸", "河岸"])

        def change(step, items, data):
            self.assertEqual(step, "glossary")
            data["terms"].append({"src": "bank", "zh": next(replies), "note_en_once": False, "context": "river"})
            return data

        model = Model(change, names=[("flange", "凸缘")])
        from unittest.mock import patch
        progress = []
        desk = self.desk()
        desk.say = progress.append
        with patch.object(self, "desk", return_value=desk):
            result = self.glossary(model)
        self.assertEqual(sum("03 通读" in s for s in progress), 2)
        self.assertIn("resolve", str(progress))
        self.assertIn("同级章节序号风格保持一致", model.calls[0][2])
        self.assertEqual(len(model.calls), 3)
        self.assertIn("银行", model.calls[1][2])
        self.assertNotIn("flange", model.calls[2][2])
        self.assertEqual({x["src"]: x["zh"] for x in result["terms"]}, {"bank": "河岸", "flange": "凸缘"})
        self.glossary(model)
        self.assertEqual(len(model.calls), 3)


    def test_unresolved_only_one_round(self):
        self.source(block(1, "bank " + prose(4900)), block(2, "bank " + prose(500)))
        values = iter(["银行", "河岸", ""])
        def choose(step, items, data):
            answer = next(values)
            if answer:
                data["terms"].append(dict(src="bank", zh=answer, context="river", note_en_once=False))
            return data
        model = Model(choose)
        result = self.glossary(model)
        self.assertEqual(result["unresolved"], ["bank"])
        self.assertIn("river", model.calls[-1][2])
        self.glossary(model)
        self.assertEqual(len(model.calls), 3)
        self.assertGreater(self.translate(), 0)
