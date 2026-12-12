"""Run while the image is built (Dockerfile): DINOv2 as one ONNX file that gives vis.embed's vectors directly, so the
service starts without PyTorch. Checked here against PyTorch; the build fails if the two disagree."""
import sys

import numpy as np
import torch
from transformers import AutoModel

OUT = sys.argv[1]


class Embed(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.m = AutoModel.from_pretrained("facebook/dinov2-small", attn_implementation="eager").eval()

    def forward(self, x):
        n = torch.nn.functional.normalize
        h = self.m(pixel_values=x).last_hidden_state
        return n(torch.cat([n(h[:, 0], dim=-1), n(h[:, 1:].mean(1), dim=-1)], -1), dim=-1)


net = Embed()
x = torch.randn(3, 3, 224, 224)
with torch.inference_mode():
    want = net(x).numpy()
with torch.no_grad():
    torch.onnx.export(net, (x,), OUT, input_names=["x"], output_names=["v"], opset_version=17,
                      dynamic_axes={"x": {0: "n"}, "v": {0: "n"}}, dynamo=False)

import onnxruntime as ort
got = ort.InferenceSession(OUT, providers=["CPUExecutionProvider"]).run(None, {"x": x.numpy()})[0]
off = float(np.abs(got - want).max())
print("largest difference from PyTorch:", off)
assert off < 1e-3
