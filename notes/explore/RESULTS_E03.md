# E03 — Kết quả: thời điểm ràng buộc quyết định (thí nghiệm 2 × 2 × 2)

Phân tích khám phá trên harness RQ1, không thay đổi kết luận H1. Đặc tả: `E03_binding_factorial.md`.
Kế hoạch: `notes/explore/E03_PLAN_2026-12-19.md` (commit `33a6918`, trước khi sửa code; cập nhật trong `8d1a95f`, trước khi chạy arm BIND-*).

## Tóm tắt

- **REQ-X tách được thành ba yếu tố, và cả ba đều góp phần.** `BIND-ARG-AA` trùng REQ-X ở mọi request (0 khác biệt),
  `BIND-FRZ-RR` trùng FROZEN, `BIND-ARG-RR` trùng ARGMAX-X. Khoảng cách FROZEN → REQ-X vì vậy được tách đúng thành:
  đọc atHome lúc truy cập, đọc các thuộc tính khác lúc truy cập, và dùng arg-max thay cho tập đóng băng.
- **W1 (G-01…G-06):** FROZEN 58 → REQ-X 6.567 phút lộ (tổng 34 owner). Đọc atHome lúc truy cập +3.178 [1.766; 4.784],
  thuộc tính khác lúc truy cập +2.126 [1.144; 3.165], arg-max +1.096 [269; 2.132], tương tác atHome × bằng chứng +820 [103; 1.852].
  Ràng buộc thời điểm chiếm phần lớn khoảng cách.
- **W3a (yêu cầu một lần, có phút ở nhà):** chủ yếu do arg-max (+375 [62; 791]); đọc atHome lúc truy cập +115 [18; 247];
  thuộc tính khác lúc truy cập làm giảm nhẹ (−15 [−28; −5]).
- **Đọc lại nhiều lần (W3b):** hiệu ứng đọc atHome lúc truy cập tăng theo R: 115 → 897 → 1.652 → 1.959 (R = 1, 5, 20, 100);
  hiệu ứng arg-max gần như không đổi (375–456). Mỗi lần đọc lại là một cơ hội để chủ dữ liệu "không ở nhà" lúc truy cập.
- **G-H0 (chỉ cấm ở nhà):** cùng hình dạng, mạnh hơn: W3b R = 100 đọc atHome lúc truy cập +16.021 [10.939; 21.358],
  arg-max +1.838. Đối chứng âm đúng: thuộc tính khác không có hiệu ứng nào (0 ở mọi workload).
- **Khi atHome đóng băng lúc ghi (`BIND-FRZ-RR`, `BIND-FRZ-RA`), `outside_L` = 0 ở mọi workload, cả hai bộ policy**, dù các thuộc tính
  khác đọc lúc nào. Khi atHome đọc lúc truy cập thì không còn: `BIND-FRZ-AR` W3b R = 100: 2.001 (main), 15.625 (G-H0).

## Thiết lập

- 8 arm mới `BIND-<ARG|FRZ>-<atHome><khác>`, evaluator exact, chế độ record_time. R = đọc lúc ghi, A = đọc lúc truy cập. "Khác" =
  dayType, onCall, minute. ARG = arg-max của p̂; FRZ = tập ACI đóng băng. Cùng chạy 3 arm cũ (FROZEN, ARGMAX-X, REQ-X) để so.
- `main`: G-01…G-06, W1, W3a–W3e (W3b với R = 1, 5, 20, 100), cấu hình như RQ1 xác nhận. `home`: G-H0, W3a–W3e.
  34 owner xác nhận. Không có câu trả lời của chủ dữ liệu (`owner_answers: none`).
- Sửa 4 file đóng băng trên nhánh explore (`pdp/types.py`, `pdp/decide.py`, `pep/pep.py`, `pep/snapshot.py`): chỉ thêm trường
  `bind_access` (mặc định rỗng) và nhánh dùng nó. Arm cũ không đổi (kiểm tra 1–2 bên dưới).
- Hiệu ứng: tổng 34 owner; khoảng tin cậy 95 % bootstrap theo owner (2.000 lần, seed 20261106). Định nghĩa trong
  `scripts/explore/e03_summarize.py`.
- Chạy 19/12/2026: `home_ref` 13:50–14:02 (code cũ, commit `33a6918`); thử 2 owner, `main`, `home`, tổng hợp 19:39–21:11 (commit `8d1a95f`).
  Bundle: `20261219T135007-…-home-ref`, `20261219T194432-…-main`, `20261219T202128-…-home`.

## Số phút lộ theo arm (tổng 34 owner)

`exp`: số phút ở nhà bị trả về. Trong ngoặc: `outside_L` (phút lộ ngoài tập L của Mệnh đề 3).

| Workload | FRZ-RR = FROZEN | FRZ-RA | FRZ-AR | FRZ-AA | ARG-RR = ARGMAX-X | ARG-RA | ARG-AR | ARG-AA = REQ-X |
|---|---|---|---|---|---|---|---|---|
| main W1 | 58 (0) | 113 (0) | 1.197 (1.164) | 4.510 (4.429) | 411 (371) | 1.133 (1.060) | 2.152 (2.096) | 6.567 (6.463) |
| main W3a | 58 (0) | 49 (0) | 133 (118) | 132 (117) | 416 (376) | 369 (338) | 544 (515) | 543 (514) |
| main W3b R5 | 58 (0) | 53 (0) | 959 (938) | 785 (764) | 416 (376) | 379 (344) | 1.471 (1.431) | 1.279 (1.239) |
| main W3b R20 | 58 (0) | 57 (0) | 1.704 (1.681) | 1.507 (1.484) | 416 (376) | 404 (365) | 2.269 (2.218) | 2.061 (2.010) |
| main W3b R100 | 58 (0) | 58 (0) | 2.029 (2.001) | 1.849 (1.821) | 416 (376) | 405 (365) | 2.538 (2.481) | 2.356 (2.300) |
| main W3c | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| main W3d | 57 (0) | 66 (0) | 759 (743) | 1.329 (1.310) | 395 (356) | 460 (414) | 1.875 (1.823) | 2.750 (2.693) |
| main W3e | 52 (0) | 46 (0) | 852 (840) | 673 (661) | 364 (328) | 219 (189) | 1.607 (1.561) | 1.431 (1.385) |
| home W3a | 183 (0) | 183 (0) | 378 (339) | 378 (339) | 1.537 (1.425) | 1.537 (1.425) | 1.748 (1.699) | 1.748 (1.699) |
| home W3b R100 | 183 (0) | 183 (0) | 15.720 (15.625) | 15.720 (15.625) | 1.537 (1.425) | 1.537 (1.425) | 18.042 (17.878) | 18.042 (17.878) |
| home W3d | 145 (0) | 145 (0) | 6.974 (6.953) | 6.974 (6.953) | 1.503 (1.402) | 1.503 (1.402) | 12.173 (12.038) | 12.173 (12.038) |
| home W3e | 147 (0) | 147 (0) | 7.292 (7.260) | 7.292 (7.260) | 1.464 (1.374) | 1.464 (1.374) | 10.767 (10.678) | 10.767 (10.678) |

W3b R = 1 và W3c của `home` trùng W3a. Đầy đủ: `E03_cells.csv`.

## Hiệu ứng trên số phút lộ (exp; tổng 34 owner, [KTC 95 %])

| Workload | Đọc atHome lúc truy cập | Arg-max (ARG − FRZ) | Thuộc tính khác lúc truy cập | atHome × bằng chứng | Ba chiều (/4) | Góc ARG-AA − FRZ-RR |
|---|---|---|---|---|---|---|
| main W1 | 3.178 [1.766; 4.784] | 1.096 [269; 2.132] | 2.126 [1.144; 3.165] | 820 [103; 1.852] | 109 [−19; 264] | 6.509 [3.739; 9.366] |
| main W3a | 115 [18; 247] | 375 [62; 791] | −15 [−28; −5] | 72 [10; 151] | 9,5 [1; 21] | 485 [157; 907] |
| main W3b R5 | 897 [350; 1.527] | 423 [138; 738] | −102 [−295; 5] | 161 [−160; 469] | 3,5 [−13; 20] | 1.221 [536; 2.028] |
| main W3b R20 | 1.652 [643; 2.969] | 456 [169; 775] | −105 [−319; 13] | 207 [−234; 646] | 0 [−8; 9] | 2.003 [904; 3.436] |
| main W3b R100 | 1.959 [798; 3.422] | 430 [141; 752] | −93 [−305; 22] | 156 [−285; 587] | 2,3 [−3; 10] | 2.298 [1.040; 3.891] |
| main W3d | 1.434 [541; 2.544] | 817 [265; 1.544] | 380 [20; 935] | 903 [259; 1.809] | 62 [−1; 171] | 2.693 [1.223; 4.570] |
| main W3e | 971 [273; 1.814] | 500 [88; 1.153] | −127 [−368; 8] | 514 [−343; 1.882] | 36 [2; 95] | 1.379 [354; 2.824] |
| home W3a | 203 [21; 430] | 1.362 [157; 3.202] | 0 | 16 [−140; 186] | 0 | 1.565 [378; 3.319] |
| home W3b R5 | 8.485 [5.377; 11.650] | 2.316 [719; 4.340] | 0 | 1.923 [607; 3.768] | 0 | 10.800 [7.227; 14.492] |
| home W3b R20 | 13.328 [8.942; 17.802] | 1.981 [402; 4.103] | 0 | 1.254 [−276; 3.216] | 0 | 15.309 [10.744; 19.870] |
| home W3b R100 | 16.021 [10.939; 21.358] | 1.838 [366; 3.863] | 0 | 968 [−235; 2.645] | 0 | 17.859 [12.655; 23.150] |
| home W3d | 8.750 [5.097; 12.615] | 3.279 [1.322; 5.455] | 0 | 3.841 [1.752; 6.301] | 0 | 12.028 [7.888; 16.388] |
| home W3e | 8.224 [4.171; 12.702] | 2.396 [458; 4.802] | 0 | 2.158 [−271; 5.900] | 0 | 10.620 [5.825; 15.614] |

Kết quả trên `outside_L` gần như giống hệt (`E03_effects.csv`). Main W3c: mọi hiệu ứng bằng 0, vì không arm nào để lộ phút nào.
Cột "Ba chiều" dùng chia 4 để đẳng thức góc = 3 hiệu ứng chính + ba chiều đúng; giá trị theo "chia 2" của đặc tả gấp đôi
(`interaction_3way_spec_half`), xem câu hỏi E03-1.

## Cách đọc

- **Cơ chế của "đọc atHome lúc truy cập":** nếu ở phút truy cập chủ dữ liệu không ở nhà, mọi phút của khoảng yêu cầu được xét như
  "không ở nhà", kể cả các phút thực sự ở nhà. Đọc lại nhiều lần ở các thời điểm khác nhau làm hiệu ứng này cộng dồn (W3b).
- **Không có record ở phút truy cập** ở 18–62 % số request (`E03_no_record_at_access.csv`; W3d 0 %). Khi đó atHome lúc truy cập là cả
  miền giá trị, nên arm đọc lúc truy cập không trả gì cho request đó. Các con số trên đã gồm hiệu ứng này; nếu mọi phút truy cập đều có
  record thì hiệu ứng đọc lúc truy cập có thể lớn hơn.
- **Thuộc tính khác lúc truy cập** làm tăng mạnh trên W1 và W3d (giờ làm việc lúc truy cập khác giờ lúc ghi), giảm nhẹ trên W3a/W3e.
  Với FRZ, đọc chúng lúc truy cập không làm lộ phút ở nhà ngoài L (`outside_L` = 0) nhưng làm tăng số lần trả sai phút không ở nhà:
  `wrong_releases` của FRZ-RA trên W1 là 464, so với 58 của FROZEN.

## Kiểm tra

36 kiểm tra qua, 0 lỗi (`E03_checks.csv`):
- 3 arm cũ của `main` trùng bundle RQ1 xác nhận `20261126T175219-v0.2.0-rq1-confirm` (918 dòng, mọi giá trị).
- 3 arm cũ của `home` trùng `home_ref`, chạy bằng code trước khi sửa (816 dòng).
- `BIND-ARG-RR` = ARGMAX-X và `BIND-FRZ-RR` = FROZEN: số đếm theo (owner, workload, R) và danh sách record trả về theo từng request
  (1.258 dòng main, 1.122 dòng home, 0 khác).
- `BIND-ARG-AA` và REQ-X: 0 request khác nhau (không cần giải thích bằng record xung đột).
- `outside_L` = 0 cho `BIND-FRZ-RR` và `BIND-FRZ-RA` ở cả hai bộ policy.
- Đủ 11 arm cho mọi (owner, workload, R): 306 đơn vị main, 272 đơn vị home.
- G-H0: hiệu ứng thuộc tính khác = 0 ở mọi workload (đối chứng âm).
- Mỗi owner: đẳng thức góc = 3 hiệu ứng chính + ba chiều (chia 4) đúng.
- Trước khi chạy: 41 test E03 và toàn bộ 613 test qua.

## Giới hạn

- Khoảng tin cậy bootstrap theo owner, 34 owner; không có kiểm định, không đăng ký trước.
- Các workload dùng chung request: W3a, W3b R = 1 và W3c của `home` cho kết quả trùng nhau.
- So khớp từng request dựa trên (request_id, lần xuất hiện trong arm), vì dòng C11 không có R; số đếm vẫn so theo (owner, workload, R).
- Mọi arm BIND-* dùng evaluator exact; không có arm Kleene hay BDD tương ứng.

## File

`E03_cells.csv`, `E03_effects.csv`, `E03_equal_checks.csv`, `E03_aa_reqx_diffs.csv` (rỗng), `E03_no_record_at_access.csv`,
`E03_checks.csv`, `bundles_E03.txt`, `E03_PLAN_2026-12-19.md`, `QUESTIONS_FOR_LAM.md`, `logs/`.
Thư mục `results/explore/e03/{main,home,home_ref}/` và các bundle giữ trên máy lab.
