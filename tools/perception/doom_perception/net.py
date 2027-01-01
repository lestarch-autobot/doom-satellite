"""The perception network: one 320x168 frame in; wall distances per screen column, a list of objects and a compass out."""

import io

import numpy as np
import onnxruntime
import torch
from torch import nn
from torch.nn import functional as F

from .labels import CLASSES, COLUMNS

KINDS = 6
GRID_H, GRID_W, STRIDE = 42, 80, 4


def block(i, o, stride=1):
    return nn.Sequential(nn.Conv2d(i, o, 3, stride, 1, bias=False), nn.BatchNorm2d(o), nn.ReLU(True))


class Residual(nn.Module):
    def __init__(self, c, dilation=1):
        super().__init__()
        self.body = nn.Sequential(
            nn.Conv2d(c, c // 2, 1, bias=False), nn.BatchNorm2d(c // 2), nn.ReLU(True),
            nn.Conv2d(c // 2, c // 2, 3, 1, dilation, dilation, bias=False), nn.BatchNorm2d(c // 2), nn.ReLU(True),
            nn.Conv2d(c // 2, c, 1, bias=False), nn.BatchNorm2d(c),
        )  # fmt: skip

    def forward(self, x):
        return x + self.body(x)


class Perception(nn.Module):
    """Input: float RGB in [0, 1], N x 3 x 168 x 320."""

    def __init__(self, c=32):
        super().__init__()
        self.stem = nn.Sequential(block(3, 24, 2), block(24, c, 2))  # stride 4: 42 x 80
        self.down1 = nn.Sequential(block(c, 2 * c, 2), Residual(2 * c), Residual(2 * c), Residual(2 * c))  # 21 x 40
        self.down2 = nn.Sequential(block(2 * c, 4 * c, 2), *[Residual(4 * c, d) for d in (1, 2, 4, 1)])  # 11 x 20
        self.up1, self.up0 = nn.Conv2d(4 * c, 2 * c, 1), nn.Conv2d(2 * c, c, 1)
        self.fuse1 = Residual(2 * c)
        self.objects = nn.Sequential(block(c, 2 * c), nn.Conv2d(2 * c, len(CLASSES) + 3, 1))  # heat, log depth, dx, log width
        # Walls: collapse the picture to one vector per column, then let neighbouring columns talk.
        self.squash = nn.Sequential(nn.Conv2d(c, 24, 1), nn.ReLU(True))
        self.columns = nn.Sequential(
            nn.Conv1d(24 * GRID_H, 192, 1), nn.ReLU(True),
            nn.Conv1d(192, 192, 5, padding=2, groups=4), nn.ReLU(True),
            nn.Conv1d(192, 192, 5, padding=4, dilation=2, groups=4), nn.ReLU(True),
            nn.Conv1d(192, 4 + 2 * KINDS, 1),
        )  # fmt: skip
        # Heading relative to the level's right-angled walls, as a direction four times as fast, and how sure it is.
        self.compass = nn.Sequential(nn.Conv1d(192, 16, 1), nn.ReLU(True), nn.Flatten(), nn.Linear(16 * COLUMNS, 64), nn.ReLU(True), nn.Linear(64, 3))
        self.slime = nn.Sequential(block(c, 16), nn.Conv2d(16, 1, 1))
        # Per column: is there a step down too tall to climb back up, and how far off. Reads the picture itself, not the wall features.
        self.drop = nn.Sequential(nn.Conv2d(c, 16, 1), nn.ReLU(True), nn.Flatten(1, 2), nn.Conv1d(16 * GRID_H, 96, 1), nn.ReLU(True), nn.Conv1d(96, 96, 5, padding=2), nn.ReLU(True), nn.Conv1d(96, 2, 1))  # fmt: skip
        nn.init.constant_(self.objects[-1].bias[: len(CLASSES)], -5.0)

    def forward(self, x):
        a = self.stem(x * 2 - 1)
        b = self.down1(a)
        c = self.down2(b)
        b = self.fuse1(b + F.interpolate(self.up1(c), size=b.shape[-2:], mode="nearest"))
        a = a + F.interpolate(self.up0(b), size=a.shape[-2:], mode="nearest")
        features = self.columns[:-1](self.squash(a).flatten(1, 2))
        return self.objects(a), self.columns[-1](features), self.compass(features), self.slime(a)[:, 0], self.drop(a)


def on_cpu(net):
    """The same network run by ONNX Runtime, which takes less than half the time PyTorch does on a CPU."""
    file, options = io.BytesIO(), onnxruntime.SessionOptions()
    torch.onnx.export(net, torch.zeros(1, 3, GRID_H * STRIDE, GRID_W * STRIDE), file, input_names=["x"], dynamic_axes={"x": {0: "n"}}, dynamo=False)
    options.intra_op_num_threads = torch.get_num_threads()
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # busy waiting slows the rest of the player
    session = onnxruntime.InferenceSession(file.getvalue(), options, providers=["CPUExecutionProvider"])
    return lambda x: [torch.from_numpy(v) for v in session.run(None, {"x": x.numpy()})]


class Perceiver:
    """Runs the network and turns its output into plain numbers."""

    def __init__(self, weights, pal, device="cpu"):
        state = torch.load(weights, map_location=device, weights_only=True)
        self.net = Perception(len(state["stem.1.0.weight"])).to(device).eval()
        missing, extra = self.net.load_state_dict(state, strict=False)
        if extra or any(not k.startswith("drop.") for k in missing):
            raise ValueError(f"{weights} is not a network for this code: missing {missing}, not expected {extra}")
        self.drops = not missing  # networks trained before the drop output existed do not have it
        self.pal = torch.tensor(np.asarray(pal, np.float32) / 255, device=device)
        self.device = device
        if device == "cpu":
            self.net = on_cpu(self.net)

    @torch.inference_mode()
    def __call__(self, indexed, threshold=0.4):
        """`indexed` is the native palette-index frame (at least 168 x 320)."""
        x = self.pal[torch.as_tensor(np.array(indexed[:168]), device=self.device).long()].permute(2, 0, 1)[None]
        obj, col, compass, slime, drop = self.net(x)
        out = decode(obj, col, threshold)[0]
        out["slime"] = slime[0].sigmoid().cpu().numpy()
        if self.drops:
            there, logz = drop[0].cpu().numpy()
            out["drop"] = np.where(there > 0, np.exp(np.clip(logz, -4, 3) + 5.5), 0.0)
        c, s, logs = compass[0].tolist()
        out["square"], out["square_sd"] = float(np.arctan2(s, c)) / 4, float(np.exp(np.clip(logs, -5, 2))) / 4  # radians, modulo 90 degrees
        return out


def decode(obj, col, threshold=0.4):
    """Per frame: wall and obstacle distance, their spread and kind for each column, plus detected objects."""
    n = len(CLASSES)
    heat = obj[:, :n].sigmoid()
    peak = (heat == F.max_pool2d(heat, 3, 1, 1)) & (heat > threshold)
    heat, reg, peak, col = heat.cpu().numpy(), obj[:, n:].cpu().numpy(), peak.cpu().numpy(), col.cpu().numpy()
    out = []
    for i in range(len(heat)):
        found = []
        for c, y, x in zip(*np.nonzero(peak[i])):
            logz, dx, logw = reg[i, :, y, x]
            found.append((float(heat[i, c, y, x]), int(c), float((x + 0.5 + dx) * STRIDE), float((y + 0.5) * STRIDE),
                          float(np.exp(logw * 2 + 3)), float(np.exp(logz + 5.5))))  # fmt: skip
        found.sort(reverse=True)
        kept = []
        for f in found:  # one object can light up two classes; keep the stronger
            if all(abs(f[2] - k[2]) > max(6, 0.3 * k[4]) or abs(f[3] - k[3]) > 16 or abs(np.log(f[5] / k[5])) > 0.3 for k in kept):
                kept.append(f)
        out.append({
            "wall": np.exp(col[i, 0] + 5.5), "wall_sd": np.exp(col[i, 1]), "block": np.exp(col[i, 2] + 5.5), "block_sd": np.exp(col[i, 3]),
            "wall_kind": col[i, 4 : 4 + KINDS].argmax(0), "block_kind": col[i, 4 + KINDS :].argmax(0),
            "objects": [dict(score=s, cls=c, x=x, y=y, width=w, depth=z) for s, c, x, y, w, z in kept],
        })  # fmt: skip
    return out


assert COLUMNS == GRID_W
