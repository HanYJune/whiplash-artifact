#!/usr/bin/env python3
"""
bf_torch.py -- PyTorch port of the Bigger Fish (Cook et al.) CNN-LSTM website-
fingerprinting classifier, used here as the classifier for both channel arms
(net_probe predictor / tlb_probe TLBleed-style baseline). Same architecture and
eval protocol for both, so the comparison is apples-to-apples; only the input
trace produced by csv_to_dataset.py differs.

Architecture:
  cnn_lstm  (trace length >= 2000):
    Conv1D(256,k16,s3,relu,VALID) -> MaxPool1D(4,SAME)
    Conv1D(256,k8 ,s3,relu,SAME ) -> MaxPool1D(4,SAME)
    LSTM(32, return_sequences=True) -> Flatten -> Dropout(0.7) -> Dense(C,softmax)
  small_cnn_lstm (length < 2000): drops the 2nd Conv+Pool, first conv kernel=32.
  Adam(3e-4), categorical cross-entropy, 100 epochs, EarlyStopping(patience=2,
  restore_best), validation_split=0.1 (last 10% of train, unshuffled).
Eval: StratifiedShuffleSplit(n_splits=10, test_size=0.1, random_state=666), per
  split standardize X by TRAIN scalar mean/std, report top-1/top-5 mean +/- std.

Keras->Torch fidelity notes:
  - Conv1D is channels-last in Keras; we feed Conv1d as (B,C,L) via permute.
  - Keras padding='same' with stride>1 pads asymmetrically (PyTorch 'same' only
    supports stride 1) -> _same_pad() replicates Keras exactly (conv pads 0,
    maxpool pads -inf so padding can't win the max).
  - Keras LSTM default recurrent_activation='sigmoid' == torch nn.LSTM gates.
  - Glorot(conv/linear/lstm-ih) + orthogonal(lstm-hh) init to match Keras defaults.
  - categorical_crossentropy(softmax,one-hot) == CrossEntropyLoss(logits,index).

Data:
  --data may be (a) a prepared .npz with arrays x,y,domains (e.g. from
  csv_to_dataset.py; x already per-trace max-normalized, shape (N,L) or (N,L,C)),
  or (b) a directory of .pkl files in Bigger Fish's format (ported get_data,
  per-trace max-normalized here).

Usage:
  python3 ml/bf_torch.py --data wf.npz [--n-validation 10] [--epochs 100]
"""
import argparse, math, os, pickle, copy, sys
import numpy as np

try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
except ImportError:
    raise SystemExit("PyTorch not found -- run on the GPU box (pip install torch).")

from sklearn.model_selection import StratifiedShuffleSplit
from sklearn.metrics import top_k_accuracy_score, confusion_matrix


# ----------------------------- model ---------------------------------------
def _same_pad(L, k, s):
    """(left,right) padding so output length == ceil(L/s), matching Keras 'same'."""
    out = math.ceil(L / s)
    total = max(0, (out - 1) * s + k - L)
    return total // 2, total - total // 2


class CNNLSTM(nn.Module):
    def __init__(self, input_len, n_classes, in_channels=1, small=False,
                 filters=256, strides=3, pool=4, units=32, dropout=0.7):
        super().__init__()
        self.small = small
        self.strides, self.pool = strides, pool
        k1 = 32 if small else 16
        self.conv1 = nn.Conv1d(in_channels, filters, k1, stride=strides)  # VALID
        self.k1 = k1
        if not small:
            self.conv2 = nn.Conv1d(filters, filters, 8, stride=strides)   # SAME
            self.k2 = 8
        self.lstm = nn.LSTM(filters, units, batch_first=True)
        self.drop = nn.Dropout(dropout)
        T = self._seq_len(input_len)
        self.fc = nn.Linear(T * units, n_classes)
        self._init_weights()

    def _seq_len(self, L):
        # conv1 VALID
        L = (L - self.k1) // self.strides + 1
        # maxpool SAME
        L = math.ceil(L / self.pool)
        if not self.small:
            # conv2 SAME (output = ceil(L/stride))
            L = math.ceil(L / self.strides)
            L = math.ceil(L / self.pool)
        return L

    def _init_weights(self):
        for m in [self.conv1, self.fc] + ([self.conv2] if not self.small else []):
            nn.init.xavier_uniform_(m.weight)
            if m.bias is not None:
                nn.init.zeros_(m.bias)
        for name, p in self.lstm.named_parameters():
            if "weight_ih" in name:
                nn.init.xavier_uniform_(p)
            elif "weight_hh" in name:
                nn.init.orthogonal_(p)
            elif "bias" in name:
                nn.init.zeros_(p)

    def _maxpool_same(self, x):
        l, r = _same_pad(x.shape[-1], self.pool, self.pool)
        if l or r:
            x = F.pad(x, (l, r), value=float("-inf"))
        return F.max_pool1d(x, kernel_size=self.pool, stride=self.pool)

    def forward(self, x):              # x: (B, L, C)
        x = x.transpose(1, 2)          # -> (B, C, L)
        x = F.relu(self.conv1(x))      # VALID
        x = self._maxpool_same(x)
        if not self.small:
            l, r = _same_pad(x.shape[-1], self.k2, self.strides)
            if l or r:
                x = F.pad(x, (l, r))   # conv SAME pads with 0
            x = F.relu(self.conv2(x))
            x = self._maxpool_same(x)
        x = x.transpose(1, 2)          # -> (B, T, filters) for LSTM
        x, _ = self.lstm(x)            # return_sequences=True -> (B, T, units)
        x = torch.flatten(x, 1)        # -> (B, T*units)
        x = self.drop(x)
        return self.fc(x)              # logits (softmax folded into the loss)


# ----------------------------- data ----------------------------------------
def get_data(path):
    """Port of Bigger Fish's get_data. .npz -> (x,y,domains) as-is; directory of
    .pkl -> per-trace max-normalized (their cached-npz convention)."""
    if path.endswith(".npz"):
        f = np.load(path, allow_pickle=True)
        return f["x"], f["y"], list(f["domains"])
    if not os.path.isdir(path):
        raise RuntimeError(f"{path}: not a .npz or directory")
    cache = os.path.join(path, "data.npz")
    if os.path.exists(cache):
        f = np.load(cache, allow_pickle=True)
        return f["x"], f["y"], list(f["domains"])

    traces, labels = [], []
    for fn in [x for x in os.listdir(path) if x.endswith(".pkl")]:
        with open(os.path.join(path, fn), "rb") as fh:
            while True:
                try:
                    data = pickle.load(fh)
                    ti, li = data[0], data[1]
                    if isinstance(ti[0], list):
                        traces.extend(ti)
                    else:
                        traces.append(ti)
                    labels.append(li)
                except EOFError:
                    break
    traces = np.array(traces, dtype=np.float64)
    if tor:
        traces = traces[:, 0:50000:100]
    else:
        traces = traces / traces.max(axis=1)[:, None]
    domains = list(set(labels))
    m = {x: i for i, x in enumerate(domains)}
    y = np.array([m[x] for x in labels])
    np.savez(cache, x=traces, y=y, domains=domains)
    return traces, y, domains


# --------------------------- train / eval -----------------------------------
def _forward_logits(model, X, device, batch=64):
    """Mini-batched forward -> logits on `device` (no grad). Whole-set eval forwards OOM
    at long trace length; chunk them. X: tensor or ndarray."""
    outs = []
    for i in range(0, len(X), batch):
        xb = X[i:i + batch]
        if not torch.is_tensor(xb):
            xb = torch.as_tensor(xb, dtype=torch.float32)
        outs.append(model(xb.to(device)))
    return torch.cat(outs, 0)


def train_one(model, Xtr, ytr, device, epochs=100, batch=32, lr=3e-4,
              patience=2, val_split=0.1, verbose=False, on_epoch=None):
    """Keras-style fit: last `val_split` of train as validation (unshuffled),
    Adam, CrossEntropy, EarlyStopping(min val_loss, patience, restore_best).
    on_epoch(ep, train_loss, val_loss, improved, stopped) is called once per epoch
    (1-based ep) for progress tracking."""
    n = len(Xtr)
    nval = max(1, int(round(n * val_split)))
    Xv, yv = Xtr[-nval:], ytr[-nval:]
    Xt, yt = Xtr[:-nval], ytr[:-nval]
    Xt = torch.as_tensor(Xt, dtype=torch.float32)
    yt = torch.as_tensor(yt, dtype=torch.long)
    Xv = torch.as_tensor(Xv, dtype=torch.float32)        # keep on CPU; forward in chunks
    yv = torch.as_tensor(yv, dtype=torch.long, device=device)

    opt = torch.optim.Adam(model.parameters(), lr=lr)
    lossf = nn.CrossEntropyLoss()
    best_loss, best_state, wait = float("inf"), None, 0
    best_epoch = 0
    for ep in range(epochs):
        model.train()
        perm = torch.randperm(len(Xt))
        run_loss, seen = 0.0, 0
        for i in range(0, len(Xt), batch):
            idx = perm[i:i + batch]
            xb = Xt[idx].to(device)
            yb = yt[idx].to(device)
            opt.zero_grad()
            loss = lossf(model(xb), yb)
            loss.backward()
            opt.step()
            run_loss += loss.item() * len(idx); seen += len(idx)
        tr_loss = run_loss / max(seen, 1)
        model.eval()
        with torch.no_grad():
            vloss = lossf(_forward_logits(model, Xv, device, batch), yv).item()
        improved = vloss < best_loss
        if improved:
            best_loss, best_state, wait, best_epoch = vloss, copy.deepcopy(model.state_dict()), 0, ep + 1
        else:
            wait += 1
        stopped = wait >= patience
        if verbose:
            print(f"    epoch {ep+1}: train_loss={tr_loss:.4f} val_loss={vloss:.4f}")
        if on_epoch:
            on_epoch(ep + 1, tr_loss, vloss, improved, stopped)
        if stopped:
            break
    if best_state is not None:
        model.load_state_dict(best_state)
    return model, dict(best_val_loss=best_loss, best_epoch=best_epoch)


def classify(X, y, n_validation=10, epochs=100, batch=32, lr=3e-4, patience=2,
             device="cpu", verbose=False, dropout=0.7):
    if X.ndim == 2:
        X = X[:, :, None]                       # (N,L) -> (N,L,1)
    n_classes = int(np.unique(y).size)
    small = X.shape[1] < 2000
    skf = StratifiedShuffleSplit(n_splits=10, test_size=0.1, random_state=666)
    trues, probs = [], []
    best = None                                  # best-top1 split's model + preprocessing
    for si, (tr, te) in enumerate(list(skf.split(X, y))[:n_validation]):
        Xtr, Xte = X[tr].astype(np.float64), X[te].astype(np.float64)
        # PER-CHANNEL standardize (Keras-parity scalar dropped): essential once
        # channels have heterogeneous scales.
        mean = Xtr.mean(axis=(0, 1), keepdims=True)
        std = Xtr.std(axis=(0, 1), keepdims=True)
        Xtr = (Xtr - mean) / (std + 1e-6)
        Xte = (Xte - mean) / (std + 1e-6)
        model = CNNLSTM(X.shape[1], n_classes, in_channels=X.shape[2],
                        small=small, dropout=dropout).to(device)
        _, info = train_one(model, Xtr, y[tr], device, epochs, batch, lr, patience,
                            verbose=verbose and n_validation == 1)
        model.eval()
        with torch.no_grad():
            p = torch.softmax(_forward_logits(model, Xte, device, batch), dim=1).cpu().numpy()
        trues.append(y[te]); probs.append(p)
        top1 = top_k_accuracy_score(y[te], p, k=1, labels=range(n_classes)) * 100
        top5 = top_k_accuracy_score(y[te], p, k=5, labels=range(n_classes)) * 100
        print(f"  split {si+1}/{n_validation}: top1={top1:.2f}% top5={top5:.2f}% "
              f"(best epoch {info['best_epoch']}, val_loss {info['best_val_loss']:.4f})")
        if best is None or top1 > best["top1"]:
            best = dict(state_dict={k: v.cpu() for k, v in model.state_dict().items()},
                        top1=float(top1), top5=float(top5), split=si + 1,
                        mean=mean, std=std,                 # per-channel standardize
                        length=X.shape[1], in_channels=X.shape[2], n_classes=n_classes,
                        small=small, dropout=dropout)
    return trues, probs, best


def report_per_class(trues, probs, domains, nc, top_n=15):
    """Pool every fold's held-out predictions and break the error down by class:
    a per-class top-1 table (worst-first, the classes actually costing accuracy) and
    a confusion matrix. Pooling across folds gives each class ~n_validation*test_size
    samples, enough to read confusion *structure* (which pairs collide) -- the thing the
    aggregate top1/top5 hides."""
    yt = np.concatenate(trues)
    yp = np.concatenate([p.argmax(1) for p in probs])
    labels = list(range(nc))
    names = [str(domains[i]) if i < len(domains) else str(i) for i in labels]

    cm = confusion_matrix(yt, yp, labels=labels)
    support = cm.sum(axis=1)
    correct = np.diag(cm)
    acc = np.where(support > 0, correct / np.maximum(support, 1) * 100.0, np.nan)

    # for each class, the single class it is most often confused WITH (off-diagonal peak)
    off = cm.copy()
    np.fill_diagonal(off, 0)
    top_conf_idx = off.argmax(axis=1)
    top_conf_n = off.max(axis=1)

    order = np.argsort(np.nan_to_num(acc, nan=-1.0))      # worst classes first
    print(f"\nper-class top-1 (worst {min(top_n, nc)} of {nc}):")
    print(f"  {'class':<28} {'acc%':>6} {'n':>4}  most-confused-with")
    for ci in order[:top_n]:
        conf = (f"{names[top_conf_idx[ci]]} ({top_conf_n[ci]})"
                if top_conf_n[ci] > 0 else "-")
        print(f"  {names[ci]:<28} {acc[ci]:>6.1f} {int(support[ci]):>4}  {conf}")
    valid = acc[~np.isnan(acc)]
    print(f"  macro per-class top-1 mean {np.mean(valid):.2f}  "
          f"min {np.min(valid):.1f} ({names[order[0]]})")



def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help=".npz (x,y,domains) or dir of .pkl")
    ap.add_argument("--n-validation", type=int, default=10)
    ap.add_argument("--trace-length", type=int, default=-1)
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--batch-size", type=int, default=32)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--patience", type=int, default=2)
    ap.add_argument("--dropout", type=float, default=0.7,
                    help="pre-FC dropout (0.7 = Bigger Fish default; try 0.5 if underfitting)")
    ap.add_argument("--save-model", default=None,
                    help="path to save the best-top1 split's model (state_dict + standardize "
                         "mean/std + arch/domains) for later inference")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--cpu", action="store_true")
    args = ap.parse_args()

    np.random.seed(args.seed); torch.manual_seed(args.seed)
    device = "cuda" if (torch.cuda.is_available() and not args.cpu) else "cpu"

    X, y, domains = get_data(args.data)
    if args.trace_length != -1:
        X = X[:, :args.trace_length]

    nc = int(np.unique(y).size)
    in_ch = X.shape[2] if X.ndim == 3 else 1
    model_kind = "small_cnn_lstm" if X.shape[1] < 2000 else "cnn_lstm"
    print(f"device={device}  X={X.shape}  classes={nc}  channels={in_ch}  model={model_kind}")

    trues, probs, best = classify(X, y, args.n_validation, args.epochs, args.batch_size,
                                  args.lr, args.patience, device,
                                  dropout=args.dropout)
    t1 = [top_k_accuracy_score(trues[i], probs[i], k=1, labels=range(nc)) * 100 for i in range(len(trues))]
    t5 = [top_k_accuracy_score(trues[i], probs[i], k=5, labels=range(nc)) * 100 for i in range(len(trues))]
    print(f"\ntop1 acc {np.mean(t1):.2f}  std {np.std(t1):.2f}")
    print(f"top5 acc {np.mean(t5):.2f}  std {np.std(t5):.2f}")
    report_per_class(trues, probs, domains, nc)
    if args.save_model and best is not None:
        torch.save(best["state_dict"], args.save_model)        # weights only
        print(f"saved weights (split {best['split']}, top1 {best['top1']:.2f}) -> {args.save_model}")


if __name__ == "__main__":
    main()
