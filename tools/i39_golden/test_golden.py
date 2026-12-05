import unittest


class GoldenTest(unittest.TestCase):
    def test_model_fixture_specializes_mode_and_prompt_count(self):
        from golden import model_fixture, torch_model

        torch = torch_model.torch
        graph = model_fixture(torch.nn.Identity(), 3, "semantic")
        self.assertEqual(graph.merge, 0)
        self.assertEqual(graph.seg_type.tolist(), [[0], [0], [0]])
        graph = model_fixture(torch.nn.Identity(), 1, "instance")
        self.assertEqual(graph.merge, -1)
        self.assertEqual(graph.seg_type.tolist(), [[1]])
