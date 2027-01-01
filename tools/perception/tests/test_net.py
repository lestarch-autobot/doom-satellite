"""The player runs the network through ONNX Runtime; it must see what the trained network sees."""

import unittest

import numpy as np
import torch

from doom_perception.env import WEIGHTS
from doom_perception.net import Perception, on_cpu


class SameNetwork(unittest.TestCase):
    def test_matches_pytorch(self):
        state = torch.load(WEIGHTS, map_location="cpu", weights_only=True)
        net = Perception(len(state["stem.1.0.weight"])).eval()
        net.load_state_dict(state)
        x = torch.rand(3, 3, 168, 320, generator=torch.Generator().manual_seed(1))
        with torch.inference_mode():
            for a, b in zip(net(x), on_cpu(net)(x), strict=True):
                np.testing.assert_allclose(a.numpy(), b.numpy(), atol=1e-3)


if __name__ == "__main__":
    unittest.main()


def test_far_enemy_weighs_more_and_near_or_harmless_does_not():
    from doom_perception.labels import OBJECT
    from doom_perception.train import targets

    objects = np.zeros((1, 3), OBJECT)
    objects["cls"] = [[2, 2, 7]]
    objects["depth"] = [[200, 700, 700]]
    objects["cx"], objects["cy"], objects["w"], objects["h"] = [[40, 160, 280]], 80, 8, 10
    weight = targets(objects, 4.0)[1]
    assert weight[0, 2, 20, 10] == 1 and weight[0, 2, 20, 40] == 4 and weight[0, 7, 20, 70] == 1
    assert (targets(objects)[1] == 1).all()
