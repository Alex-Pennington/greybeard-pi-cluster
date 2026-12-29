# SPDX-License-Identifier: GPL-3.0-or-later
"""Check a synthetic result against precomputed packed payload digests."""
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

TRUTH = {
    29120102: "7f376778619c5c6d86830043978b91fd216fc9d3e90579acbba4d7de3dc30c53",
    29120103: "9d369d756aedbe3421b39c3361d3bb61a18dca4451df0f063e95655aaeb481fb",
    29120104: "11777a1c999ae410533f3f193f48a5cb17f64d776a786a322fadb76834d28885",
    29120107: "65f9e9aab2db25f73610635050d60088e637ec09557010e0948cf883265ee702",
    29120111: "380db2c6b29a52692ea3fcd96fa418a7714f72f41d7b70551ec83f335bbaebc8",
    29120112: "1a7edc4841a6029aaf796b01986bbc824fc03c4f4d179ef074e0425b250afa19",
    29120113: "4425b0e78197fac6bad343aae913c9180f05feb72757113f2a8af6b92db2e748",
    29120114: "c3585ab0f493cd794e69d632bde8248664caa06049487dcb0aea4261ec01c453",
    29120200: "7913a2bea59e23f5ad23cd87944f0446c7c5b22048866574e900b2c5281bd78d",
    29120201: "f26f2dd5c0d95fbcf0b73f3c34c9dd988ac8474eccd741fdabc723e740152e48",
    29120202: "6f9602050ae19c70c9729c5cb50cdaefe216c9f3e0e0f753372dab23b07d7934",
    29120203: "695250a820fc5d6742ea23ad12cadd1d24534c4aef687be98f1499a388ee43b8",
    29120204: "b6b8b9210608e826ff2adbc1da8d1dd39d736d80c1470a6733b4d41ee5ff6e44",
    29120205: "7202a27140955105ffa31f20cc02d625f14d0ece37a443a64a005b709e91e720",
    29120206: "7360545ab511dab5111465b18028975adb66ae8b4ef6bd24d1e8f83006b0da75",
    29120207: "69bc4f01172d71ea8c4d00bf9ace8aa3a45f69d4d971f409b17b9d4e5aeadf6e",
    29120208: "1d6d73cf7313fd84a759e39d5cda5d325853a51586b9405de89ed3cd75c60b47",
    29120209: "0253567c6054dfcbcdc152a7c0e56d93339be39fd903d6687166653b5117d2fc",
    29120210: "dc0f3426d5964f1bdc39cf4457715736dc9d91c91a93b6a42421c150a91565ff",
    29120211: "bd3a4c4c896bdbcc249b7d4f1628b8ed1e4a25fbf7f48737ae9d5f2492438c56",
    29120212: "94456ffca92f7ca869bdf23515a82ed5426f59f11fe3a0845977714eb32f7ed7",
    29120213: "3fe0558bdd3dafc13c7b97289b51ae69ca556e23b921d270ae74f8266eed88e0",
    29120214: "eef6155f7308bf1dfa6c4ac83e7db116c39d45f1f9360a351e744c65e87a3147",
    29120215: "55495e27e128d60229ac6402e2f863248c7deec4330fb5a2adc77b259afdc821",
    29120216: "daabcb594b5196b3883250bcc47d98e136c540a33e5c2517c7e0185c04047c5f",
}


def verify(task, seed, dest, code):
    assert code == "0"
    result = json.loads((Path(dest)/"result.json").read_text())
    assert set(result) == {"task", "seed", "wave", "truth", "stock", "adjacent"}
    assert result["task"] == task and type(result["seed"]) is int and result["seed"] == seed
    assert result["truth"] == TRUTH[seed] and re.fullmatch("[0-9a-f]{64}", result["wave"])
    for key in ("stock", "adjacent"):
        r = result[key]
        integers = {"acq", "wid", "eom", "end", "length", "blocks"}
        assert set(r) == integers | {"digest", "status"}
        assert all(type(r[k]) is int for k in integers)
        assert all(r[k] in (0, 1) for k in ("acq", "wid", "eom"))
        assert r["blocks"] >= 0 and r["length"] >= 0
        assert re.fullmatch("[0-9a-f]{64}", r["digest"])
        if not r["length"]:
            assert r["digest"] == sha256(b"").hexdigest()
        exact = (not task.endswith("-null") and r["acq"] and r["wid"] and r["end"] == 240
                 and r["length"] == 30 and r["digest"] == TRUTH[seed])
        label = "M" if not r["eom"] else "E" if exact else "W"
        assert r["status"] == label
        if task == "smoke":
            assert seed == 29120200 and label == "E" and r["blocks"] == 7


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit(1)
    verify(sys.argv[1], int(sys.argv[2]), *sys.argv[3:])
