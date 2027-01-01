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
        net.load_state_dict(state, strict="drop.0.weight" in state)  # weights from before the drop output leave it untrained
        x = torch.rand(3, 3, 168, 320, generator=torch.Generator().manual_seed(1))
        with torch.inference_mode():
            for a, b in zip(net(x), on_cpu(net)(x), strict=True):
                np.testing.assert_allclose(a.numpy(), b.numpy(), atol=1e-3)


if __name__ == "__main__":
    unittest.main()
