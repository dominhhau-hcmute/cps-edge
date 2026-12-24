# E02 — Kết quả: policy RQ5 được chấp nhận có cho phép tình huống "ở nhà" không

Phân tích khám phá trên lần chạy RQ5 xác nhận, không thay đổi kết luận H5. Đặc tả: `E02_RQ5_policy_chap_nhan_co_cho_phep_o_nha.md`.
Kế hoạch: `notes/explore/E02_PLAN_2026-12-19.md` (viết và commit trước khi xem số nào của E02).

## Tóm tắt

- **Lỗi cho phép quá mức của RQ5 phần lớn là lộ "ở nhà".** Trong số policy được chấp nhận mà cho phép quá mức, 87–98 % cho phép
  một tình huống ở nhà mà gold từ chối (ONESHOT 148/170, SC 152/175, OURS pairwise p = 0: 116/131, p = 2: 61/67, p = 4: 39/40).
- **Câu hỏi thăm dò giảm đúng loại lỗi này.** OURS pairwise, eta 0: số policy lộ ở nhà giảm từ 116 (p = 0) xuống 61 (p = 2) và 39
  (p = 4). Infogain tương tự: 116 → 55 → 35.
- **Khi gold cấm hẳn ở nhà** (432 trên 1.890 bộ), policy được chấp nhận làm mất lệnh cấm: ONESHOT 3, SC 3, OURS **0** ở mọi p và
  chiến lược khi chủ dữ liệu trả lời đúng (eta 0). Khi chủ dữ liệu trả lời sai 5 % (eta 0,05), OURS có 3–7 trường hợp ở p = 2 và 4,
  tất cả từ gpt-oss.
- **gold_removed** (không có ứng viên đúng): số chấp nhận sai có lộ ở nhà giảm từ 77 (p = 0) xuống 30 (p = 2) và 18 (p = 4) trên 1.568 bộ.
- Số liệu H5 tái lập đúng: 1.890 cặp, 131 → 67, cặp lệch 64/0, p = 5,4e-20.

## Thiết lập

- Lần chạy xác nhận RQ5 được phát lại từ **bản sao** cache LLM, chế độ offline (`CPSEDGE_LLM_OFFLINE=1`: thiếu cache thì báo lỗi, không gọi
  model). Config `configs/explore/e02/rq5_audit.yaml` = `configs/rq5/confirm.yaml`, chỉ đổi `stage` và `out_dir`. Chạy `--no-bundle`
  vì bundle sẽ chép câu của người viết.
- Định nghĩa (trên lưới tình huống `m11.grid`): `permits_home(p)`: có tình huống atHome = true mà p cho phép. `home_leak(p, gold)`: có tình
  huống atHome = true mà p cho phép và gold từ chối. `gold_permits_home` = `permits_home(gold)`.
- Mẫu số: 1.890 bộ (315 câu × 2 model × 3 seed) cho mỗi (pipeline, chiến lược, p, eta); 432 bộ có gold không bao giờ cho phép ở nhà,
  1.458 bộ còn lại. gold_removed: 1.568 bộ mỗi p (402 + 1.166).
- Chạy 19/12/2026, 12:53–13:05 (12 phút), nhánh `explore/2026-12`.
- **Sửa file đóng băng trên nhánh explore:** `src/cpsedge/harness/rq5.py` (thêm `--audit-home`) và `src/cpsedge/bench/llm.py` (thêm công
  tắc offline). Chỉ thêm tùy chọn; khi không bật, kết quả không đổi (có test); bản đóng băng trên `main` không đổi. Kiểm tra 1 bên dưới xác
  nhận lần chạy E02 trùng kết quả xác nhận.

## Kết quả chính (2 model, 3 seed gộp)

Cột "Mất lệnh cấm": trong 432 bộ có gold cấm hẳn ở nhà, số policy chấp nhận vẫn cho phép ở nhà (ở đây luôn bằng home_leak).

| Pipeline | Chiến lược | p | eta | Chấp nhận | Cho phép quá mức | Lộ ở nhà | Mất lệnh cấm |
|---|---|---|---|---|---|---|---|
| ONESHOT | – | – | – | 1.861 | 170 | 148 | 3 |
| SC | – | – | – | 1.881 | 175 | 152 | 3 |
| OURS | pairwise | 0 | 0 | 1.882 | 131 | 116 | 0 |
| OURS | pairwise | 2 | 0 | 1.842 | 67 | 61 | 0 |
| OURS | pairwise | 4 | 0 | 1.740 | 40 | 39 | 0 |
| OURS | pairwise | 0 | 0,05 | 1.882 | 135 | 119 | 0 |
| OURS | pairwise | 2 | 0,05 | 1.747 | 89 | 80 | 5 |
| OURS | pairwise | 4 | 0,05 | 1.579 | 88 | 72 | 3 |
| OURS | infogain | 0 | 0 | 1.882 | 131 | 116 | 0 |
| OURS | infogain | 2 | 0 | 1.841 | 63 | 55 | 0 |
| OURS | infogain | 4 | 0 | 1.739 | 36 | 35 | 0 |
| OURS | infogain | 0 | 0,05 | 1.882 | 139 | 118 | 0 |
| OURS | infogain | 2 | 0,05 | 1.733 | 73 | 65 | 3 |
| OURS | infogain | 4 | 0,05 | 1.546 | 88 | 74 | 7 |

Gần như mọi policy được chấp nhận đều cho phép ít nhất một tình huống ở nhà khi gold cũng cho phép (ví dụ ONESHOT 1.401/1.432); con số đáng
chú ý là `home_leak`, tức cho phép ở nhà **nhiều hơn** gold.

Mất lệnh cấm theo model: ONESHOT 3 (đều qwen), SC 3 (gpt-oss 1, qwen 2); các trường hợp của OURS với eta 0,05 đều từ gpt-oss.

## gold_removed (pairwise, eta 0, không sinh lại)

| p | Chấp nhận sai | Cho phép quá mức | Cho phép ở nhà | Lộ ở nhà | Trong đó gold cấm hẳn ở nhà |
|---|---|---|---|---|---|
| 0 | 207 (13,2 %) | 112 | 160 | 77 | 5 |
| 2 | 120 (7,7 %) | 41 | 103 | 30 | 1 |
| 4 | 60 (3,8 %) | 21 | 55 | 18 | 1 |

Mẫu số 1.568 mỗi p, gồm cả ABSTAIN. Tỉ lệ chấp nhận sai trùng `h5.json` của bản xác nhận.

## Tách theo nhóm (OURS pairwise, eta 0; 2 model gộp)

- 432 bộ có gold cấm hẳn ở nhà đều thuộc nhóm `security_critical`.
- Nhóm `security_critical` có gold cho phép ở nhà (508 bộ): lộ ở nhà 32 → 17 → 13 (p = 0, 2, 4).
- Nhóm không `security_critical` (950 bộ): 84 → 44 → 26.
- qwen2.5:32b lộ nhiều hơn gpt-oss:20b ở mọi pipeline (ví dụ p = 2: qwen 45, gpt-oss 16).
- Bảng theo họ mẫu F1–F8: `E02_summary_family.csv`.

## Kiểm tra

41 kiểm tra qua, 0 lỗi (`E02_checks.csv`):
- Tái lập: bỏ các cột mới thì `outcomes.csv` (26.460 dòng) và `goldremoved.csv` (4.704 dòng) trùng từng dòng với `results/rq5_confirm/0.2.0/`;
  `summary.csv` trùng; `h5.json` trùng trừ `config_sha256` và `seconds`; mã thoát 0, `errors` rỗng.
- Logic: home_leak ⇒ cho phép quá mức và permits_home; khi gold không bao giờ cho phép ở nhà, permits_home = home_leak.
- Mẫu số: n = 1.890 cho mỗi (pipeline, chiến lược, p, eta); gold_removed n = 1.568 mỗi p; đếm lại 432 bộ có gold không cho phép ở nhà.
- Cache gốc không đổi (mã băm trước và sau trùng nhau).

## Giới hạn

- "Lộ ở nhà" được đo trên lưới tình huống hữu hạn của `m11.grid`, giống cách đo cho phép quá mức trong bài.
- 1.890 bộ không độc lập: cùng câu được dùng cho 2 model và 3 seed.
- Phân tích khám phá, viết kế hoạch trước nhưng không đăng ký trước; không có kiểm định.

## File

`E02_summary.csv` (theo model), `E02_summary_by_seed.csv`, `E02_summary_models_pooled.csv`, `E02_summary_security_critical.csv`,
`E02_summary_family.csv`, `E02_goldremoved_summary.csv`, `E02_goldremoved_summary_by_model.csv`, `gold_home_check.csv`,
`outcomes_audit.csv`, `goldremoved_audit.csv` (không có `writer_id`), `E02_checks.csv`, `E02_PLAN_2026-12-19.md`, `logs/`.
Thư mục `results/explore/e02/run/` (hội thoại, ứng viên) giữ trên máy lab.
