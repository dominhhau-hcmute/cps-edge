# E09 — Kết quả: giữ đoán tốt nhất của classifier trong tập

Phân tích khám phá, không thay đổi H1. Đặc tả: `E09_giu_best_guess_trong_tap.md`. Kế hoạch: `notes/explore/E09_PLAN_2026-12-20.md`
(commit `54485b9`, trước khi chạy). Code dựng tập dùng lại từ E01.

## Tóm tắt

- **Thêm đoán tốt nhất vào tập loại đúng 71 trên 183 record của L**, khớp số `inv.L` của bài. Theo từng record: 71 phút ở nhà mà tập
  aci là `{False}` nhưng classifier nghiêng về "ở nhà".
- **ACI tự bù rất ít:** khi ACI học trên tập đã thêm (`e09_best_online`), có 4 record mới vào L. L còn 116 (−37 %), so với 112 (−39 %)
  khi chỉ hợp sau (`e09_best_post`, không chạy lại ACI).
- **Lộ trên W1 / W3a giảm từ 58 xuống 42 (online) hoặc 40 (post)**; `outside_L` = 0 với L của chính tập mới. ARGMAX-X lộ 411 / 416.
- **Chi phí nhỏ:** 597–764 phút test (1,4–1,8 %) thêm một giá trị; tỉ lệ tập `{False}` giảm từ 30,7 % xuống 30,0–30,2 %. Tiện ích W2 (COST):
  0,924 (online), 0,939 (post), so với 0,926 của FROZEN; câu hỏi cho chủ dữ liệu trên W2 tăng từ 1.424 lên 1.444 / 1.470.
- 11 kiểm tra riêng của E09 qua; các kiểm tra chung của E01 qua; annotation và store của E01 không đổi.

## Thiết lập

- Đoán tốt nhất: `"true"` nếu `round(p, 6) > round(1 − p, 6)`, ngược lại `"false"` (cách làm tròn khi nạp store và quy tắc hòa của
  `argmax_sigma`).
- `e09_best_online`: lịch `delay60`, không guard; hợp với đoán tốt nhất sau khi tính tập; ACI tính lỗi trên tập đã phát.
- `e09_best_post`: tập aci gốc hợp với đoán tốt nhất, không chạy lại ACI.
- RQ1 (W1, W3a, arm FROZEN trên tập mới) và RQ3 (W2, FROZEN, COST); mốc FROZEN và ARGMAX-X lấy từ bundle RQ1 / RQ3 xác nhận, không chạy lại.
  34 owner. Chạy 20/12/2026, 20:36–20:38.

## Kết quả (tổng 34 owner)

| Tập | L | Rời L so với aci | Mới vào L | Phút thêm giá trị | Độ phủ "ở nhà" | Tỉ lệ `{False}` | Lộ W1 | Lộ W3a | Ngoài L (W1 / W3a) | Tiện ích W2 | Câu hỏi W2 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| aci = FROZEN (bài) | 183 | – | – | – | 99,08 % | 30,65 % | 58 | 58 | 0 / 0 | 0,926 | 1.424 |
| ARGMAX-X (bài) | – | – | – | – | – | – | 411 | 416 | 371 / 376 | – | – |
| e09_best_online | 116 | 71 | 4 | 764 | 99,42 % | 30,17 % | 42 | 42 | 0 / 0 | 0,924 | 1.444 |
| e09_best_post | 112 | 71 | 0 | 597 | 99,44 % | 29,98 % | 40 | 40 | 0 / 0 | 0,939 | 1.470 |

`outside_L` của ARGMAX-X tính so với L của aci. Độ phủ của aci = 1 − 183 / 19.988; tỉ lệ `{False}` và số câu hỏi của aci lấy từ
`e01_delay60_goff` của E01 (trùng bản xác nhận). `outside_L_unconsented` trên W2 = 0 ở cả hai biến thể.

## Cách đọc

- Phần L mà đoán tốt nhất bắt được chính là 71 phút "classifier tự tin là ở nhà nhưng tập lại chắc chắn không": đúng loại lỗi mà ARGMAX
  không mắc. Hợp hai nguồn lấy được phần đó mà không kéo theo lỗi của ARGMAX (lộ 40–42 so với 411–416).
- Khi ACI học trên tập đã thêm, tỉ lệ lỗi giảm nên ngưỡng nới ra, và vài tập khác co lại: 4 record mới vào L (`L_new`). Phần bù này nhỏ so với
  71 record được loại.
- Tiện ích W2 của biến thể `post` cao hơn FROZEN một chút (0,939 so với 0,926): phút bị giữ lại được hỏi chủ dữ liệu, và chủ dữ liệu mô phỏng
  cho phép một phần. Chênh lệch này là kết quả của cả chuỗi mô phỏng với seed cố định, không ghép cặp được từng câu trả lời.

## Kiểm tra

- `E09_checks_extra.csv` (11 qua): mọi tập phát ra của `e09_best_online` chứa đoán tốt nhất; `e09_best_post` bằng đúng tập aci ∪ {đoán tốt nhất}
  ở mọi `record_id`; L của `e09_best_post` bằng đúng {record thuộc L của aci có đoán tốt nhất "false"}; |L| aci = 183 và 71 record có đoán tốt
  nhất "true" (khớp số của bài); `L_removed` = 71, `L_new` = 0 cho `post`; L của evidence = L tính lại từ annotation; `added_best_guess` của
  `post` = số record có tập thay đổi.
- `E09_checks.csv` (từ `e01_summarize.py --exp e09`): `outside_L` = 0 (W1, W3a), `outside_L_unconsented` = 0 (W2), L = `L_size` của RQ1,
  `bound_ok` ở mọi owner, đủ 34 owner mỗi bảng.
- SHA-256 của mọi file trong `data/annotations/e01_*` và `store/explore/records_e01_*.sqlite` trùng trước và sau khi chạy.
- Test (từ E01): mọi tập chứa đoán tốt nhất, kể cả p = 0,5 và float32(0,5000001) (đều cho "false"); `add_best_guess = False` trùng aci gốc;
  ACI học trên tập đã phát (`eps_rows[1]["true"]` = 0,01005 khi thêm, 0,00505 khi không).

## File

`E09_summary.csv`, `E09_owners.csv`, `E09_checks.csv`, `E09_checks_extra.csv`, `evidence.csv`, `bundles_E09.txt`, kế hoạch, `logs/`.
Annotation và store mới (`data/annotations/e09_*`, `store/explore/records_e09_*.sqlite`) giữ trên máy lab.
