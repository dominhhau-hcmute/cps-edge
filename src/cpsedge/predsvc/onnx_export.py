"""M6 on the phone (RQ6, spec 08 §M18.4: "real Android phone (ONNX Runtime Mobile) for M6").

    uv run cpsedge device onnx --owner es_00eabed2 --out android/app/src/main/assets/m6

What it does for ONE owner (the confirmatory M6 pipeline: hgb_select, ACI, eps and gamma of common.yaml):
  1. fits the score model on the owner's TRAIN part and calibrates on CAL (`run_owner`, unchanged);
  2. converts the HistGradientBoosting model to ONNX itself (`hgb_nodes`: ai.onnx.ml TreeEnsembleClassifier,
     double input and thresholds, so no float32 rounding; skl2onnx is not used: its HGB converter fails with
     the numpy / sklearn versions of the lab machine);
  3. parity: ONNX Runtime p(true) against sklearn p(true) on every TEST row (max |diff|, rows with NaN apart),
     and the ACI sets computed from the ONNX scores against the frozen sets of the sklearn scores;
  4. writes the phone assets:
       m6.onnx          the model (input "input": float64 [N, F] of the selected columns, NaN = missing)
       m6_replay.bin    TEST rows to replay at 1 row per minute (see `write_replay` for the layout), the labels
                        and times needed by ACI, and the expected p(true) from ONNX Runtime (phone parity)
       m6_meta.json     owner, eps, gamma, label delay, sorted calibration scores per class, the expected
                        ACI sets of the first pass (hash), model sha256, parity report.

The phone runs the same ACI (predsvc/online.py) on the replayed rows; `aci_replay` below is the reference the
Kotlin code mirrors line by line. ExtraSensory is public; owner ids are already pseudonyms. No field data here.
The sets computed on the phone are a measured WORKLOAD (cost of M6 on device); field decisions keep using the
GPS-based freezing of app v0.3 (phone sensor features of ExtraSensory are not computed on the phone).
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

MAGIC = b"CPSM6R2\0"          # v2: float64 features (exact parity with sklearn)
SET_CODE = {("true",): "T", ("false",): "F", ("false", "true"): "B", ("true", "false"): "B", (): "B"}


# ------------------------------------------------------------------------------------------ reference ACI
def q_from_alpha(sorted_scores: Sequence[float], alpha: float) -> float:
    """Same as predsvc.online._q_from_alpha (k-th smallest, k = ceil((n+1)(1-alpha)))."""
    n = len(sorted_scores)
    if alpha <= 0:
        return math.inf
    k = math.ceil((n + 1) * (1 - alpha))
    if k > n:
        return math.inf
    if k <= 0:
        return -math.inf
    return float(sorted_scores[k - 1])


def set_code(p: float, q_true: float, q_false: float) -> str:
    t = (1.0 - p) <= q_true
    f = p <= q_false
    return "T" if t and not f else "F" if f and not t else "B"


def aci_replay(p: Sequence[float], t: Sequence[int], y: Sequence[int], cal_true: Sequence[float],
               cal_false: Sequence[float], eps_true: float, eps_false: float, gamma: float,
               delay_s: int) -> list[str]:
    """ACI over replayed rows in order; y: 1 true, 0 false, -1 unlabelled. Mirrors online_sets('aci') and the
    Kotlin `M6Replay`: a label of row r is fed back when the first row with t >= t_r + delay is processed,
    feedback in order of (t_r + delay, r)."""
    alpha = {"true": eps_true, "false": eps_false}
    cal = {"true": list(cal_true), "false": list(cal_false)}
    q = {c: q_from_alpha(cal[c], alpha[c]) for c in cal}
    fb = sorted((int(t[r]) + delay_s, r) for r in range(len(t)) if y[r] >= 0)
    j = 0
    out: list[str] = []
    for i in range(len(p)):
        while j < len(fb) and fb[j][0] <= t[i]:
            r = fb[j][1]
            c = "true" if y[r] == 1 else "false"
            covered = out[r] in ("B", "T" if c == "true" else "F")
            alpha[c] += gamma * ((eps_true if c == "true" else eps_false) - (0.0 if covered else 1.0))
            q[c] = q_from_alpha(cal[c], alpha[c])
            j += 1
        out.append(set_code(float(p[i]), q["true"], q["false"]))
    return out


def sets_sha256(codes: Sequence[str]) -> str:
    return hashlib.sha256("".join(codes).encode()).hexdigest()


# ------------------------------------------------------------------------------------------ replay file
def write_replay(path: Path, X: np.ndarray, y: np.ndarray, t: np.ndarray, p_expected: np.ndarray) -> None:
    """Little-endian: MAGIC(8) | int32 n | int32 f | float64 X[n*f] (row-major, NaN = missing) |
    int8 y[n] (1, 0, -1) | int32 t_rel[n] (seconds from the first row) | float32 p_expected[n]."""
    X = np.ascontiguousarray(X, dtype="<f8")
    n, f = X.shape
    t = np.asarray(t, dtype=np.int64)
    t_rel = (t - (t[0] if n else 0)).astype("<i4")
    with open(path, "wb") as fh:
        fh.write(MAGIC + struct.pack("<ii", n, f))
        fh.write(X.tobytes())
        fh.write(np.asarray(y, dtype="i1").tobytes())
        fh.write(t_rel.tobytes())
        fh.write(np.asarray(p_expected, dtype="<f4").tobytes())


def read_replay(path: Path) -> dict:
    b = Path(path).read_bytes()
    if b[:8] != MAGIC:
        raise ValueError("not a CPS-Edge M6 replay file")
    n, f = struct.unpack("<ii", b[8:16])
    o = 16
    X = np.frombuffer(b, "<f8", n * f, o).reshape(n, f)
    o += 8 * n * f
    y = np.frombuffer(b, "i1", n, o)
    o += n
    t = np.frombuffer(b, "<i4", n, o)
    o += 4 * n
    p = np.frombuffer(b, "<f4", n, o)
    return {"X": X, "y": y, "t": t, "p": p}


# ------------------------------------------------------------------------------------------ conversion
def hgb_nodes(est) -> dict:
    """Flatten a binary HistGradientBoostingClassifier into TreeEnsemble arrays. HGB goes left when
    x <= num_threshold, and a missing x goes left iff missing_go_to_left: BRANCH_LEQ with the left child as the
    'true' node and missing_value_tracks_true = missing_go_to_left. Leaf values already include the learning rate;
    raw score = baseline + sum of leaves; p(class 1) = sigmoid(raw). Plain Python ints / floats only."""
    if getattr(est, "n_trees_per_iteration_", 1) != 1:
        raise ValueError("binary HistGradientBoostingClassifier expected")
    out = {k: [] for k in ("treeids", "nodeids", "featureids", "modes", "values", "true", "false", "missing",
                           "leaf_tree", "leaf_node", "leaf_value")}
    for ti, it in enumerate(est._predictors):
        nodes = it[0].nodes
        if int(np.asarray(nodes["is_categorical"]).sum()):
            raise ValueError("categorical splits are not supported")
        for ni, nd in enumerate(nodes):
            leaf = bool(nd["is_leaf"])
            out["treeids"].append(ti)
            out["nodeids"].append(ni)
            out["featureids"].append(0 if leaf else int(nd["feature_idx"]))
            out["modes"].append("LEAF" if leaf else "BRANCH_LEQ")
            out["values"].append(0.0 if leaf else float(nd["num_threshold"]))
            out["true"].append(0 if leaf else int(nd["left"]))
            out["false"].append(0 if leaf else int(nd["right"]))
            out["missing"].append(0 if leaf else int(bool(nd["missing_go_to_left"])))
            if leaf:
                out["leaf_tree"].append(ti)
                out["leaf_node"].append(ni)
                out["leaf_value"].append(float(nd["value"]))
    out["baseline"] = float(np.asarray(est._baseline_prediction).ravel()[0])
    return out


def nodes_p_true(nd: dict, X: np.ndarray) -> np.ndarray:
    """Reference evaluation of the exported arrays (what ONNX Runtime computes), float64."""
    trees: dict = {}
    for i, (t, n) in enumerate(zip(nd["treeids"], nd["nodeids"])):
        trees.setdefault(t, {})[n] = i
    leaf = {(t, n): v for t, n, v in zip(nd["leaf_tree"], nd["leaf_node"], nd["leaf_value"])}
    raw = np.full(len(X), nd["baseline"], dtype=np.float64)
    for r, x in enumerate(np.asarray(X, dtype=np.float64)):
        for t, idx in trees.items():
            n = 0
            while True:
                i = idx[n]
                if nd["modes"][i] == "LEAF":
                    raw[r] += leaf[(t, n)]
                    break
                v = x[nd["featureids"][i]]
                go_true = bool(nd["missing"][i]) if np.isnan(v) else v <= nd["values"][i]
                n = nd["true"][i] if go_true else nd["false"][i]
    return 1.0 / (1.0 + np.exp(-raw))


def to_onnx_bytes(est, n_features: int) -> bytes:
    """HistGradientBoostingClassifier -> ONNX ai.onnx.ml TreeEnsembleClassifier with DOUBLE input and double
    thresholds / weights (*_as_tensor, opset ai.onnx.ml 3), so the phone reproduces sklearn exactly. Output
    "probabilities" float [N, 2] (class 0 = False, class 1 = True), "label" int64. Needs the `onnx` package."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    nd = hgb_nodes(est)
    node = helper.make_node(
        "TreeEnsembleClassifier", ["input"], ["label", "probabilities"], domain="ai.onnx.ml",
        nodes_treeids=nd["treeids"], nodes_nodeids=nd["nodeids"], nodes_featureids=nd["featureids"],
        nodes_modes=nd["modes"], nodes_truenodeids=nd["true"], nodes_falsenodeids=nd["false"],
        nodes_missing_value_tracks_true=nd["missing"],
        nodes_values_as_tensor=numpy_helper.from_array(np.array(nd["values"], dtype=np.float64), "nodes_values"),
        class_treeids=nd["leaf_tree"], class_nodeids=nd["leaf_node"], class_ids=[0] * len(nd["leaf_tree"]),
        class_weights_as_tensor=numpy_helper.from_array(np.array(nd["leaf_value"], dtype=np.float64),
                                                        "class_weights"),
        base_values_as_tensor=numpy_helper.from_array(np.array([nd["baseline"]], dtype=np.float64), "base_values"),
        classlabels_int64s=[0, 1], post_transform="LOGISTIC")
    graph = helper.make_graph(
        [node], "cpsedge_m6",
        [helper.make_tensor_value_info("input", TensorProto.DOUBLE, [None, n_features])],
        [helper.make_tensor_value_info("label", TensorProto.INT64, [None]),
         helper.make_tensor_value_info("probabilities", TensorProto.FLOAT, [None, 2])])
    model = helper.make_model(graph, producer_name="cpsedge.predsvc.onnx_export",
                              opset_imports=[helper.make_opsetid("", 17), helper.make_opsetid("ai.onnx.ml", 3)])
    model.ir_version = 8
    onnx.checker.check_model(model)
    return model.SerializeToString()


def onnx_p_true(model_bytes: bytes, X: np.ndarray, true_index: int) -> np.ndarray:
    import onnxruntime as ort

    s = ort.InferenceSession(model_bytes, providers=["CPUExecutionProvider"])
    outs = s.run(["probabilities"], {"input": np.ascontiguousarray(X, dtype=np.float64)})
    return outs[0][:, true_index].astype(np.float32)


@dataclass
class ExportReport:
    owner: str
    n_test: int
    n_features: int
    max_abs_diff: float
    max_abs_diff_nan_rows: Optional[float]
    rows_with_nan: int
    sets_differ_vs_sklearn: int
    model_bytes: int
    replay_bytes: int
    ok: bool

    def to_json(self) -> dict:
        return dict(self.__dict__)


def export_owner(owner: str, out: Path, *, data_root: Path = Path("data"), dataset: str = "extrasensory",
                 config: str = "configs/common.yaml", model_kind: str = "hgb_select", tol: float = 1e-5,
                 to_bytes=to_onnx_bytes, p_onnx_fn=onnx_p_true) -> ExportReport:
    from cpsedge.contracts import load_common
    from cpsedge.predsvc.model import sanitize
    from cpsedge.predsvc.runner import _read
    from cpsedge.predsvc.service import feature_matrix, run_owner

    common = load_common(config)
    attr = common.protected_attribute
    eps = {k: float(v) for k, v in common.conformal["eps"][attr].items()}
    gamma = float(common.conformal.get("aci_gamma", 0.005))
    delay = int(common.conformal.get("label_delay_min", 60))
    truth = _read(data_root / "truth" / dataset / f"{owner}.parquet")
    feats = _read(data_root / "features" / dataset / f"{owner}.parquet")
    res = run_owner(owner, truth, feats, attr, "aci", eps, common.conformal.get("split", {}), model_kind,
                    common.seed, f"predsvc-{common.version}", aci_gamma=gamma, label_delay_min=delay)
    m = res.model
    if m.est is None:
        raise ValueError(f"{owner}: constant model (one class in train); choose another owner")
    est = m.est
    X_full = sanitize(feature_matrix(feats))
    te = res.split.mask("test")
    X = X_full[te][:, m.columns]
    t = truth["t_utc"].to_numpy()[te].astype(np.int64)
    lab = truth[f"label_{attr}"].astype("boolean")[te]
    y = np.where(lab.isna().to_numpy(), -1, lab.fillna(False).to_numpy(dtype=bool).astype(int)).astype(np.int8)
    true_index = list(est.classes_).index(True)
    if not hasattr(est, "_predictors"):
        raise ValueError(f"{owner}: score model is {type(est).__name__}, not HistGradientBoosting; choose another owner")

    mb = to_bytes(est, X.shape[1])
    p_sk = m.p_true(X_full[te])
    p_ox = p_onnx_fn(mb, X, true_index)
    diff = np.abs(p_sk.astype(np.float64) - p_ox.astype(np.float64))
    nan_rows = np.isnan(X).any(axis=1)

    cal = res.calibration_json["cal_scores"]
    sets_ox = aci_replay(p_ox.astype(np.float64), t, y, cal["true"], cal["false"], eps["true"], eps["false"],
                         gamma, delay * 60)
    frozen = ["T" if list(s) == ["true"] else "F" if list(s) == ["false"] else "B" for s in res.annotations["set"]]
    differ = sum(a != b for a, b in zip(sets_ox, frozen))

    out.mkdir(parents=True, exist_ok=True)
    (out / "m6.onnx").write_bytes(mb)
    write_replay(out / "m6_replay.bin", X, y, t, p_ox)
    rep = ExportReport(owner, int(len(X)), int(X.shape[1]), float(diff.max()) if len(diff) else 0.0,
                       float(diff[nan_rows].max()) if nan_rows.any() else None, int(nan_rows.sum()), int(differ),
                       len(mb), (out / "m6_replay.bin").stat().st_size,
                       ok=bool((diff.max() if len(diff) else 0.0) <= tol and differ == 0))
    meta = {
        "format": "cpsedge-m6-phone/1", "owner": owner, "attr": attr, "dataset": dataset,
        "model_version": m.version, "model_sha256": hashlib.sha256(mb).hexdigest(),
        "input_name": "input", "n_features": int(X.shape[1]), "true_index": true_index,
        "eps": eps, "gamma": gamma, "label_delay_s": delay * 60,
        "cal_scores": {"true": [float(v) for v in cal["true"]], "false": [float(v) for v in cal["false"]]},
        "n_rows": int(len(X)), "expected_sets_sha256": sets_sha256(sets_ox),
        "expected_sets_first_pass": "".join(sets_ox),
        "parity_tol": tol, "parity": rep.to_json(),
    }
    (out / "m6_meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8", newline="\n")
    return rep


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--owner", required=True)
    ap.add_argument("--out", default="android/app/src/main/assets/m6")
    ap.add_argument("--data", default="data")
    ap.add_argument("--config", default="configs/common.yaml")
    ap.add_argument("--model", default="hgb_select")
    a = ap.parse_args(argv)
    rep = export_owner(a.owner, Path(a.out), data_root=Path(a.data), config=a.config, model_kind=a.model)
    print(json.dumps(rep.to_json(), indent=1))
    print("PARITY OK" if rep.ok else "PARITY FAILED: do not ship this model (see max_abs_diff / sets_differ)")
    return 0 if rep.ok else 3


if __name__ == "__main__":
    import sys
    sys.exit(main())
