# E08 — Kết quả: RQ4 trên tập mục tiêu cố định (khối 15 phút)

Phân tích khám phá, tùy chọn; không thay H4 (H4 tính trên span). Đặc tả: `E08_RQ4_muc_tieu_co_dinh_tuy_chon.md`.
Kế hoạch: `notes/explore/E08_PLAN_2026-12-20.md` (commit `d5b6ce0`, trước khi chạy; sửa lỗi ghi file ở `aae48b6`).

## Tóm tắt

- **Cùng một tập khối cho mọi cấu hình:** 4.178 khối (W2 3.566, W3a 612; 1.327 khối dương), mỗi khóa đúng một dòng ở cả 13 cấu hình, nhãn
  trùng nhau. Có thể so AUC ghép cặp.
- **Không có shaping, AUC đã cao (0,83–0,85)**, phần lớn nhờ phút trong ngày và thứ trong tuần chứ không riêng khoảng trống
  (xem "Cách đọc").
- **Gap shaping giảm AUC rõ trên W2 và gộp:** hiệu ghép cặp so với (0, 0) từ −0,07 đến −0,12, khoảng tin cậy 95 % không chứa 0 ở mọi cấu hình,
  cả hai kẻ tấn công. Giảm nhiều hơn khi ρ lớn hơn; đổi lại, phần record trả về bị mất (retloss) từ 34 % đến 53 % trên W2.
- **W3a:** mọi cấu hình g ≥ 15 cho cùng một kết quả, vì gần như cả khoảng bị che (retloss 99 %). Hiệu −0,025 (final_gap) và −0,031
  (transcript), khoảng tin cậy chứa 0.
- Kiểm tra: harness RQ4 cũ (sau khi thêm tham số `samples`) ra lại `gap_attack.csv` trùng bundle xác nhận ở cả 78 dòng; 7 kiểm tra của chế độ
  khối qua; trong replay này đặc trưng transcript không thêm thông tin (0 record thêm sau, tỉ lệ che ở câu trả lời đầu = cuối).

## Thiết lập

- Khối = phần giao của khoảng yêu cầu với ô 15 phút căn theo UTC; chỉ giữ khối trong giờ được phép (như `span_samples`). Nhãn: có ít nhất một
  phút ở nhà. Khối âm có thể có phút không nhãn: W2 448 khối, W3a 146 khối.
- Đặc trưng: tỉ lệ khối bị che, span dài nhất giao khối, khoảng cách tới mép span gần nhất, số span, vị trí tương đối, phút bắt đầu (giờ địa
  phương), thứ; transcript thêm cờ pending, tỉ lệ che ở câu trả lời đầu, số record thêm sau.
- `HistGradientBoostingClassifier`, `GroupKFold` theo owner (5 phần, cùng cách chia cho mọi cấu hình), điểm out-of-fold. Hiệu ghép cặp: bootstrap
  theo owner, 2.000 lần, seed 20261106, dùng chung cho hai cấu hình; 2.000 / 2.000 lần rút hợp lệ ở mọi dòng.
- 13 cấu hình (g ∈ {0, 15, 30, 60}, ρ ∈ {0, 0,02, 0,05, 0,1}, bỏ g = 0 với ρ > 0), arm FROZEN, W2 và W3a, 34 owner. Chạy 20/12/2026,
  19:00–19:08.

## AUC theo cấu hình (kẻ tấn công transcript; [KTC 95 %])

| g | ρ | W2 AUC | W2 retloss | W3a AUC | W3a retloss | Gộp AUC | Gộp retloss |
|---|---|---|---|---|---|---|---|
| 0 | 0 | 0,848 [0,770; 0,914] | 0 | 0,785 [0,691; 0,880] | 0 | 0,839 [0,757; 0,907] | 0 |
| 15 | 0 | 0,767 | 0,335 | 0,754 | 0,989 | 0,765 | 0,394 |
| 15 | 0,1 | 0,737 | 0,429 | 0,754 | 0,989 | 0,742 | 0,479 |
| 30 | 0 | 0,763 | 0,393 | 0,754 | 0,989 | 0,763 | 0,446 |
| 30 | 0,1 | 0,744 | 0,476 | 0,754 | 0,989 | 0,751 | 0,523 |
| 60 | 0 | 0,749 | 0,440 | 0,754 | 0,989 | 0,757 | 0,489 |
| 60 | 0,1 | 0,728 | 0,534 | 0,754 | 0,989 | 0,733 | 0,575 |

Kẻ tấn công final_gap tại (0, 0): W2 0,833, W3a 0,741, gộp 0,827. Đầy đủ: `E08_auc.csv` (gồm precision / recall tại FPR ≤ 0,05).

## Hiệu ghép cặp so với (0, 0) (`delta_auc`, [KTC 95 %])

| g | ρ | W2 transcript | W2 final_gap | Gộp transcript | Gộp final_gap |
|---|---|---|---|---|---|
| 15 | 0 | −0,081 [−0,133; −0,036] | −0,070 [−0,120; −0,027] | −0,074 [−0,125; −0,034] | −0,069 [−0,121; −0,026] |
| 15 | 0,1 | −0,111 [−0,172; −0,053] | −0,091 [−0,146; −0,040] | −0,097 [−0,155; −0,045] | −0,091 [−0,150; −0,036] |
| 30 | 0 | −0,085 [−0,139; −0,036] | −0,071 [−0,122; −0,023] | −0,076 [−0,129; −0,029] | −0,079 [−0,138; −0,022] |
| 30 | 0,1 | −0,104 [−0,166; −0,044] | −0,087 [−0,147; −0,030] | −0,089 [−0,148; −0,033] | −0,091 [−0,156; −0,029] |
| 60 | 0 | −0,099 [−0,158; −0,041] | −0,085 [−0,143; −0,028] | −0,082 [−0,138; −0,031] | −0,082 [−0,142; −0,025] |
| 60 | 0,1 | −0,120 [−0,189; −0,053] | −0,102 [−0,167; −0,037] | −0,106 [−0,170; −0,042] | −0,103 [−0,173; −0,036] |

W3a (mọi g ≥ 15): transcript −0,031 [−0,083; 0,003], final_gap −0,025 [−0,101; 0,030]. Đầy đủ: `E08_paired.csv`.

## Cách đọc

- Tập khối gồm cả khối được trả đủ; phút bắt đầu và thứ trong tuần tự chúng đã đoán được "ở nhà" phần nào. Vì vậy AUC tại (0, 0) không phải
  "thông tin từ khoảng trống", và AUC sau shaping (0,73–0,77) vẫn cao. Đại lượng cần đọc là hiệu ghép cặp, đặt cạnh retloss.
- Trên W2, shaping làm giảm AUC 0,07–0,12 với retloss 34–53 %: mỗi điểm giảm AUC tốn nhiều record. Trên W3a, shaping gần như che hết khoảng
  yêu cầu nhưng AUC chỉ giảm khoảng 0,03 và không có ý nghĩa thống kê, vì phần còn lại của tín hiệu nằm ở thời điểm của khối.
- Kết quả cùng chiều với H4 gốc (shaping giảm AUC) trên một tập mục tiêu không đổi giữa các cấu hình.

## Kiểm tra

- Harness cũ `python -m cpsedge.harness.rq4` (config riêng, `out_dir` riêng) sau khi thêm `owner_task(..., samples="spans")`: `gap_attack.csv`
  trùng bundle `20261126T213114-v0.2.0-rq4-confirm`, 78 dòng, mọi cột (dung sai 1e-12).
- `E08_checks.csv` (7 qua): `errors` rỗng; mọi (owner, workload) có file; mỗi khóa đúng một dòng ở mỗi cấu hình trong 13 (4.178 khóa);
  nhãn trùng giữa các cấu hình; W2 và W3a có khối và khối dương; replay: 0 record thêm sau câu trả lời đầu, tỉ lệ che đầu = cuối.
- 13 test (`tests/test_explore_e08.py`): đặc trưng của yêu cầu 60 phút đúng lưới (4 khối) và lệch lưới (5 khối), khối bị che hoàn toàn, yêu cầu
  không có span; `paired_boot_auc`: hai bảng giống nhau cho hiệu 0, xáo dòng không đổi kết quả, khóa trùng / thiếu / nhãn khác thì báo lỗi.
- Lần chạy đầu (18:48) lỗi khi ghi `blocks.parquet` (tên cột điểm trùng giữa W2 và W3a) và đã bị dừng; đã sửa, chạy lại lúc 18:58. Log ghi commit
  `d5b6ce0` vì bản sửa được commit sau khi bắt đầu chạy; code chạy là code của commit `aae48b6`.

## File

`E08_auc.csv`, `E08_paired.csv`, `E08_checks.csv`, `bundles_E08.txt`, kế hoạch, `logs/`. `blocks.parquet` (theo dòng: owner, thời điểm,
nhãn ở nhà) giữ trên máy lab, không có trong bundle.
