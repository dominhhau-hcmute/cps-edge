# E01 — Kết quả: lịch nhãn của ACI và guard d = 60

Phân tích khám phá, không thay đổi kết luận H1–H6. Đặc tả: `E01_lich_nhan_ACI_va_guard.md`.
Kế hoạch: `notes/explore/E01_PLAN_2026-12-19.md` (commit `438d4a4`, cập nhật `551d25a` trước lần chạy đầy đủ).

## Tóm tắt

- **Tiền đề của Mệnh đề 3 giữ ở mọi lịch nhãn thử.** Số bản ghi của L chờ nhãn cùng lúc (d_L) lớn nhất là 43,
  dưới 60, kể cả khi **không có nhãn nào** (`none`). |L| nằm trong giới hạn bài đang công bố (d = 60) ở **34/34 owner,
  ở cả 15 phương án**.
- **Nhãn thưa không làm L tăng trong dữ liệu này.** Không có nhãn nào: |L| = 174; nhãn sau 60 phút (như bản xác nhận):
  |L| = 183. Ngưỡng lấy từ tập calibration đã giữ L nhỏ; cập nhật ACI theo nhãn không phải yếu tố chính ở đây.
- **Guard d = 60 giảm L 25–51 % và giảm phút ở nhà bị lộ trên W3a 29–62 %**, nhưng giá phải trả lớn: tỉ lệ phút có
  thể trả tự động (tập `{False}`) giảm từ khoảng 31 % xuống 4–12 %; guard ép 36–59 % số phút test; trên W2 số câu hỏi
  cho chủ dữ liệu tăng 44–105 % và tỉ lệ bị giữ lại tăng từ 0,20–0,24 lên 0,37–0,45. Tiện ích W2 (ô COST) chỉ đổi
  từ −5,1 đến +0,7 điểm phần trăm, vì chủ dữ liệu mô phỏng trả lời các câu hỏi đó.
- **Guard bật ở 20–27 trên 34 owner.** Nguyên nhân chính: khoảng 4.800–4.960 phút không có nhãn mà có tập `{False}`
  nằm trong bộ đếm mãi mãi (đúng như đặc tả đã cảnh báo).
- **`outside_L` = 0 ở mọi phương án** (W1, W3a) và `outside_L_unconsented` = 0 trên W2.

## Thiết lập

- 34 owner xác nhận, 43.243 phút test, 73 ngày test, 19.988 phút có nhãn "ở nhà" (n_H). ε (true) = 0,01; γ = 0,005.
- 5 lịch nhãn × guard (tắt, d = 60). Guard ép theo cách **B** (kết quả chính, đúng giả mã mục 7 của đặc tả); cách **A**
  chạy kèm làm phân tích độ nhạy (tag `*_g60a`). Tổng 15 phương án, 30 lần chạy RQ1/RQ3.
- Lịch `withheld`: phương án A′ (Lâm chọn 19/12/2026).
- RQ1: arm FROZEN, W1 + W3a. RQ3: arm FROZEN, `acq = COST`, không giới hạn ngân sách, eta_test = 0. Mọi phương án dùng cùng
  các yêu cầu của `data/workloads_confirm` (so sánh ghép cặp; mục tiêu W3a được chọn từ tập ACI gốc).
- Chạy ngày 19/12/2026, 11:02–11:15 (13 phút), nhánh `explore/2026-12`.

## Kết quả (tổng 34 owner)

| Lịch nhãn | Nhãn / ngày | Guard | \|L\| | d_L lớn nhất | Owner trong giới hạn d = 60 | Phút bị guard ép | Tập `{False}` | Lộ W1 / W3a | Tiện ích W2 (COST) | Câu hỏi W2 | Tỉ lệ giữ lại W2 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| delay60 | 427 | tắt | 183 | 32 | 34 | 0 % | 30,7 % | 58 / 58 | 0,926 | 1.424 | 0,244 |
| delay60 | 427 | B | 138 | 32 | 34 | 35,8 % | 11,6 % | 41 / 41 | 0,907 | 2.044 | 0,367 |
| eod | 289 | tắt | 180 | 38 | 34 | 0 % | 30,9 % | 79 / 79 | 0,942 | 1.381 | 0,241 |
| eod | 289 | B | 114 | 38 | 34 | 43,0 % | 5,8 % | 49 / 49 | 0,890 | 2.099 | 0,391 |
| rand10 | 44 | tắt | 135 | 24 | 34 | 0 % | 31,4 % | 42 / 42 | 0,937 | 1.230 | 0,215 |
| rand10 | 44 | B | 66 | 18 | 34 | 56,7 % | 4,2 % | 16 / 16 | 0,926 | 2.402 | 0,444 |
| withheld | 33 | tắt | 178 | 40 | 34 | 0 % | 32,1 % | 76 / 76 | 0,920 | 1.177 | 0,199 |
| withheld | 112 | B | 106 | 38 | 34 | 59,2 % | 4,0 % | 43 / 43 | 0,927 | 2.407 | 0,447 |
| none | 0 | tắt | 174 | 43 | 34 | 0 % | 32,3 % | 76 / 76 | 0,931 | 1.180 | 0,200 |
| none | 0 | B | 102 | 38 | 34 | 59,2 % | 3,9 % | 42 / 42 | 0,930 | 2.413 | 0,449 |

"Tập `{False}`": tỉ lệ phút test có tập `{False}`, gần đúng phần có thể trả tự động. "Tỉ lệ giữ lại W2": trung bình
`withhold_rate` theo owner, có trọng số `requested`. Dòng `delay60` tắt guard là bản tái lập của kết quả xác nhận
(183 trên 19.988 phút ở nhà; 58 phút lộ trên W3a), trùng từng owner với bundle RQ1 và RQ3 xác nhận.

Hiệu ứng của guard B (so với cùng lịch, guard tắt):

| Lịch nhãn | \|L\| | Lộ W3a | Câu hỏi W2 | Tiện ích W2 |
|---|---|---|---|---|
| delay60 | −25 % | −29 % | +44 % | −1,9 điểm % |
| eod | −37 % | −38 % | +52 % | −5,1 điểm % |
| rand10 | −51 % | −62 % | +95 % | −1,1 điểm % |
| withheld | −40 % | −43 % | +105 % | +0,7 điểm % |
| none | −41 % | −45 % | +104 % | −0,1 điểm % |

## Guard: cách A so với cách B (phân tích độ nhạy)

| Lịch nhãn | \|L\| A / B | Lộ W3a A / B | Phút \["true"\] bị đổi (B) | Tiện ích W2 A / B | Câu hỏi W2 A / B |
|---|---|---|---|---|---|
| delay60 | 138 / 138 | 41 / 41 | 4.648 | 0,909 / 0,907 | 1.953 / 2.044 |
| eod | 127 / 114 | 55 / 49 | 4.566 | 0,890 / 0,890 | 2.157 / 2.099 |
| rand10 | 66 / 66 | 16 / 16 | 9.445 | 0,912 / 0,926 | 2.197 / 2.402 |
| withheld | 106 / 106 | 43 / 43 | 10.315 | 0,880 / 0,927 | 2.143 / 2.407 |
| none | 102 / 102 | 42 / 42 | 9.335 | 0,893 / 0,930 | 2.199 / 2.413 |

|L| và số phút lộ giống nhau ở 4/5 lịch; chỉ `eod` khác (A để lộ nhiều hơn). B đổi 4.566–10.315 phút "từ chối hẳn" thành
"giữ lại", sinh thêm câu hỏi trên W2; tiện ích W2 của B cao hơn hoặc bằng A. Chênh lệch W2 giữa hai cách là kết quả của
cả chuỗi mô phỏng chủ dữ liệu với seed cố định, không ghép cặp được từng câu trả lời (file 00 mục 5.4).

## Kiểm tra

124 kiểm tra qua, 0 lỗi (`E01_checks.csv`):
- Tái lập `e01_delay60_goff`: tập và `eps_json` trùng tuyệt đối từng dòng ở 34 owner; `qhat_json` lệch tối đa trong
  dung sai 1e-8 (`reproduction_notes.txt`; lệch do `calibration.json` lưu điểm calibration làm tròn 8 chữ số).
- `exposure.csv` của `e01_delay60_goff` (W1, W3a) trùng dòng FROZEN của bundle `20261126T175219-v0.2.0-rq1-confirm`;
  `tradeoff.csv` trùng dòng FROZEN / COST / budget rỗng / eta_test 0 của `20261126T182250-v0.2.0-rq3-confirm`.
- `outside_L` = 0 (RQ1) và `outside_L_unconsented` = 0 (RQ3) ở mọi phương án; mọi bảng đủ 34 owner.
- L của `evidence.csv` bằng `L_size` của `L_per_owner.csv` trong lần chạy RQ1 của từng phương án.
- `bound_ok` đúng ở mọi (owner, phương án).

## Giới hạn và cách đọc

- `rand10` là **một** lần rút cố định; không cho biết độ biến thiên giữa các lần rút.
- `withheld` hào phóng về số nhãn: mọi phút đủ điều kiện đều được trả lời, kể cả phút không ai yêu cầu. Khi có guard,
  guard đổi nhiều phút thành hai giá trị nên chúng đủ điều kiện được hỏi: số nhãn tăng từ 2.378 lên 8.195 (vòng phản hồi).
- Bộ đếm guard tính cả phút không có nhãn trong dữ liệu (khoảng 26 % phút test) và giữ chúng mãi, đúng quy tắc trong bài.
  Đây là lý do guard bật sớm và lâu. Một guard không đếm phút không nhãn hoặc có hạn chờ chưa được chạy
  (câu hỏi 3 trong `QUESTIONS_FOR_LAM.md`).
- Số phút lộ trên W1 bằng số trên W3a ở mọi phương án, như ở bản xác nhận.
- W2 là ô `COST` (Bảng IV của bài dùng ô `ALL`). `exp_W2` gồm cả phút chủ dữ liệu đã cho phép.
- Khóa `online` và `test_coverage` trong `calibration.json` của các tag mới mô tả lần chạy gốc, không mô tả tag mới.

## File

`E01_summary.csv` (1 dòng / phương án), `E01_owners.csv` (theo owner), `evidence.csv` (theo owner × phương án),
`E01_checks.csv`, `reproduction_notes.txt`, `bundles_E01.txt` (danh sách 31 bundle: 1 bundle dựng tập + 30 lần chạy),
`E01_PLAN_2026-12-19.md`, `QUESTIONS_FOR_LAM.md`. Annotation và store mới: `data/annotations/e01_*`,
`store/explore/records_e01_*.sqlite` (giữ trên máy lab).
