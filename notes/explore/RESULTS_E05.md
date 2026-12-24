# E05 — Kết quả: refresh lộ do trạng thái đầu tiên hay do tích lũy; workload R8

Phân tích khám phá, không thay đổi H1. Đặc tả: `E05_refresh_ghim_trang_thai_va_R8.md`. Kế hoạch: `notes/explore/E05_PLAN_2026-12-20.md`
(commit `65d35f8`, trước khi chạy).

## Tóm tắt

- **Trên W3b (đọc lại), refresh lộ nhiều hơn FROZEN (ROLL 89 so với 58) gần như hoàn toàn ở các yêu cầu tới *trước* mốc ghim** của khối:
  85 so với 58 (+27 trong tổng +31). Ở các yêu cầu đó, ROLL dùng trạng thái 6 giờ mới nhất trước lúc truy cập, là trạng thái **cũ hơn
  cả lúc ghi record**; PIN dùng tập đóng băng nên bằng FROZEN. Sau mốc ghim, phần do các trạng thái sau chỉ là +4 [1; 8].
- **Trên W3e (mỗi yêu cầu ngay sau một lần hiệu chỉnh lại), ghim vào trạng thái đầu tiên giảm mạnh số phút lộ:** PIN 11 so với FROZEN 52
  (d_first −41 [−88; −7]). Các trạng thái sau thêm +9 [1; 24] (PIN 11 → ROLL 20), khớp với mức tăng ×1,82 của bản xác nhận.
- **Ngẫu nhiên hóa (RAND so với ROLL) gần như không đổi gì:** +1 (W3e), −1 (W3b R100), −4 (W3f); khoảng tin cậy chứa 0.
- **R8 (W3f, 8 lần đọc rải hết phần còn lại của trace) cho cùng kết quả như W3b R ≥ 5:** ROLL 89, PIN 58, FROZEN 58.
- **Kiểm tra bắt buộc của PREREG giữ:** `outside_union_L` = 0 cho mọi arm refresh, kể cả PIN; `veto_outside_frozen` = 0. 15 kiểm tra qua.

## Thiết lập

- Arm mới `REFRESH-PIN`: tập của record dùng trạng thái 6 giờ **đầu tiên tại hoặc sau lúc ghi record**, cố định mãi; trước khi mốc đó tới,
  dùng tập đóng băng (ghi log `pin-frozen`). Cùng luật tính tập như ROLL.
- Ba hiệu (theo owner, rồi tổng; KTC 95 % bootstrap theo owner, 2.000 lần, seed 20261106): `d_first = PIN − FROZEN`,
  `d_accum = ROLL − PIN`, `d_rand = RAND − ROLL`. Đây là **hiệu ròng**; mỗi hiệu kèm `gained` (chỉ arm đầu trả) và `lost`
  (chỉ arm sau trả). `pre_pin`: yêu cầu tới trước mốc ghim của record cuối khối; `post_pin`: còn lại.
- W3f (R8): cùng 724 mục tiêu như W3b; 8 yêu cầu/mục tiêu tại t.end + 5 phút + k·step, step = (phần còn lại của trace − 5 phút)/8.
  19 mục tiêu sát cuối trace có step = 0. Mỗi mục tiêu chạm 1–8 trạng thái 6 giờ (trung vị 4).
- 5 arm: FROZEN, FRESH-VETO, REFRESH-ROLL, REFRESH-RAND, REFRESH-PIN; workload W3b (R = 1, 5, 20, 100), W3e, W3f; 34 owner.
  Chạy 20/12/2026, 16:55–17:08.
- Sửa file đóng băng trên nhánh explore: `predsvc/refresh.py`, `context/assemble.py`, `pdp/types.py`, `harness/rq1.py` (chỉ thêm
  mode `pin` và arm mới). ROLL, RAND, FROZEN, FRESH-VETO trùng bundle xác nhận (kiểm tra 1).

## Phân tách (số record ở nhà bị lộ, tổng 34 owner)

| Workload | Nhóm | FROZEN | PIN | ROLL | RAND | VETO | d_first | d_accum | d_rand |
|---|---|---|---|---|---|---|---|---|---|
| W3e | tất cả | 52 | 11 | 20 | 21 | 17 | −41 [−88; −7] | +9 [1; 24] | +1 [0; 3] |
| W3e | pre_pin | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| W3e | post_pin | 52 | 11 | 20 | 21 | 17 | −41 [−88; −7] | +9 [1; 24] | +1 [0; 3] |
| W3b R100 | tất cả | 58 | 58 | 89 | 88 | 56 | 0 | +31 [−1; 89] | −1 [−11; 7] |
| W3b R100 | pre_pin | 58 | 58 | 85 | 82 | 54 | 0 | +27 [−5; 85] | −3 [−12; 3] |
| W3b R100 | post_pin | 58 | 15 | 19 | 21 | 17 | −43 [−90; −9] | +4 [1; 8] | +2 [0; 6] |
| W3f | tất cả | 58 | 58 | 89 | 85 | 56 | 0 | +31 [−1; 89] | −4 [−15; 3] |
| W3f | pre_pin | 58 | 58 | 85 | 81 | 54 | 0 | +27 [−5; 85] | −4 [−15; 3] |
| W3f | post_pin | 52 | 11 | 20 | 20 | 17 | −41 [−88; −7] | +9 [1; 24] | 0 |

Gained / lost (tổng, nhóm "tất cả"): W3e d_first 0 / 41, d_accum 9 / 0, d_rand 1 / 0; W3b R100 d_accum 33 / 2, d_rand 3 / 4;
W3f d_accum 33 / 2, d_rand 1 / 5.

Ngoài L lúc ghi (`outside_L`): W3e FROZEN 0, PIN 0, ROLL 3, RAND 4; W3b R100 0, 0, 33, 30. Mọi record lộ của PIN đều nằm trong L lúc ghi.

KTC của W3b pre_pin rộng vì phần lộ tập trung ở một owner: `es_0a986513` có ROLL 27, PIN 0 trên W3b R100.

Nhóm `pre_pin` và `post_pin` có thể cùng lộ một record, nên tổng hai nhóm có thể lớn hơn nhóm "tất cả" (W3b FROZEN: 58 ở cả hai nhóm).

## Tăng dần trên W3e (record ở nhà khác nhau đã lộ sau mỗi trạng thái, tổng 34 owner)

| Trạng thái k | 0 | 1 | 2 | 3 | 4 | 5 | 6 | ≥ 7 |
|---|---|---|---|---|---|---|---|---|
| Số owner còn trạng thái k | 21 | 20 | 20 | 17 | 11 | 6 | 6 | ≤ 6 |
| FROZEN | 52 | 52 | 52 | 52 | 52 | 52 | 52 | 52 |
| PIN | 11 | 11 | 11 | 11 | 11 | 11 | 11 | 11 |
| ROLL | 11 | 13 | 15 | 15 | 15 | 15 | 20 | 20 |
| RAND | 12 | 13 | 15 | 15 | 16 | 16 | 21 | 21 |
| FRESH-VETO | 11 | 12 | 13 | 13 | 13 | 13 | 17 | 17 |

Owner có ít trạng thái hơn giữ nguyên số cuối của mình. 13 owner không có yêu cầu W3e nào. FROZEN và PIN không đổi theo k, đúng định nghĩa;
ROLL tăng 11 → 20 qua 6 trạng thái.

Có 12 trong 591 khối W3e mà mốc ghim của ít nhất một record khác mốc của yêu cầu W3e đầu tiên (`E05_pin_blocks.csv`); ở các khối còn
lại, PIN trên W3e đúng là "ghim vào trạng thái đầu tiên".

## R8 so với W3b (số record ở nhà bị lộ; trong ngoặc: ngoài L lúc ghi)

| Arm | W3b R1 | W3b R5 | W3b R20 | W3b R100 | W3f (R8) |
|---|---|---|---|---|---|
| FROZEN | 58 (0) | 58 (0) | 58 (0) | 58 (0) | 58 (0) |
| REFRESH-PIN | 58 (0) | 58 (0) | 58 (0) | 58 (0) | 58 (0) |
| REFRESH-ROLL | 85 (31) | 89 (33) | 89 (33) | 89 (33) | 89 (33) |
| REFRESH-RAND | 78 (24) | 84 (27) | 86 (28) | 88 (30) | 85 (29) |
| FRESH-VETO | 54 (0) | 56 (0) | 56 (0) | 56 (0) | 56 (0) |

`outside_union_L` = 0 ở mọi ô của các arm refresh. W3f khác W3b cả về số lần lặp lẫn khoảng rải, nên không quy chênh lệch cho riêng
yếu tố nào.

## Cách đọc

- Phần lớn khoảng cách "refresh lộ hơn FROZEN" trên W3b không phải do tích lũy qua nhiều lần hiệu chỉnh lại, mà do ROLL áp một trạng thái
  6 giờ **có trước lúc ghi record** cho những yêu cầu tới sớm (ngay sau khối). Lần tính lại đầu tiên **sau** lúc ghi lại lộ **ít hơn** tập
  đóng băng (PIN 15 so với 58 ở nhóm post_pin; 11 so với 52 trên W3e).
- Tích lũy qua các trạng thái sau có thật nhưng nhỏ: +4 trên W3b, +9 trên W3e.
- Theo phương án (A) của đặc tả: ba hiệu được báo là hiệu ròng, kèm tách pre_pin / post_pin. Nếu chọn (B), dùng các dòng post_pin để
  diễn giải d_first, d_accum, và báo dòng pre_pin riêng là "trạng thái 6 giờ cũ hơn lúc ghi". Số liệu cho cả hai cách đều có sẵn
  (câu hỏi E05-1).

## Kiểm tra

15 kiểm tra qua, 0 lỗi (`E05_checks.csv`):
- FROZEN, FRESH-VETO, REFRESH-ROLL, REFRESH-RAND trên W3b và W3e trùng bundle RQ1 xác nhận `20261126T175219-v0.2.0-rq1-confirm`
  (680 dòng, mọi cột). Số gộp ra lại: W3e FROZEN 52, ROLL 20, RAND 21; W3b R100 FROZEN 58, ROLL 89.
- `contract_checks.csv` toàn 0 (1.360 dòng), gồm `outside_union_L` (612 dòng, 204 của PIN) và `veto_outside_frozen` (204).
- Log của PIN: mỗi record đúng một trạng thái `pin-<k>`, và k bằng mốc tính lại từ thời điểm của record.
- d = gained − lost; số lộ tính lại từ C11 và annotation `aci` bằng `exposure.csv`.
- W3f: mục tiêu trùng W3b/R1 ở mọi owner, yêu cầu đầu tiên cùng t_access; bản chép W3b/W3e trùng SHA-256 với bản gốc.
- Trước khi chạy: 16 test E05 và toàn bộ test qua.
- Bảng tăng dần W3e lần đầu tính sai (owner hết trạng thái bị bỏ khỏi tổng); đã sửa script và chạy lại phần tổng hợp. Số liệu của lần
  chạy không đổi.

## Giới hạn

- `d_rand` là một lần rút ngẫu nhiên (seed cố định), không phải trung bình.
- Phần lộ tập trung ở ít owner (21 owner có yêu cầu W3e; trên W3b phần pre_pin chủ yếu ở một owner), nên KTC rộng.
- R8 dùng 8 lần lặp và bước rải là lựa chọn của tài liệu; PREREG chỉ nêu "repeats spread over the whole trace" (câu hỏi E05-2).

## File

`E05_decomposition.csv` (theo owner và tổng, có KTC), `E05_growth.csv`, `E05_r8.csv`, `E05_pin_blocks.csv`, `E05_checks.csv`,
`bundles_E05.txt`, `E05_PLAN_2026-12-20.md`, `QUESTIONS_FOR_LAM.md`, `logs/`. `results/explore/e05/0.2.0/raw/` (gồm
`refresh_<arm>.jsonl`) giữ trên máy lab tới khi Lâm xác nhận.
