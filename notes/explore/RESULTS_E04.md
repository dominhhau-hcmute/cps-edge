# E04 — Kết quả: tấn công A4 (provider sập đúng lúc truy cập)

Phân tích khám phá, không thay đổi giả thuyết nào. Đặc tả: `E04_mat_provider_A4.md`. Kế hoạch: `notes/explore/E04_PLAN_2026-12-19.md`
(commit `32bd3b6`, trước khi chạy).

**Đây là trường hợp xấu nhất được chọn ra, không phải tỉ lệ tấn công thành công.** Các khối được chọn bằng nhãn thật, tập đóng băng và
giá trị provider thật, là những thứ kẻ tấn công không có.

## Tóm tắt

- **ARGMAX (Cedar mặc định: bỏ thuộc tính không biết) trả về record mà gold cấm, ở cả 3 template, khi provider sập:**
  G-A4-01: 120 record (8 khối), G-A4-02: 617 record (44 khối), G-A4-03: 209 record (14 khối). Khi provider hoạt động: 0.
- **STRICT, PARTIAL, KLEENE, BDD, FROZEN: 0 record trả sai** ở mọi template, cả khi provider sập lẫn khi hoạt động.
- **Cái giá của sự an toàn:** khi provider sập, ở các khối đối chứng mà quyết định phụ thuộc provider (G-A4-01, G-A4-03), 5 arm an toàn
  không trả record nào (utility 0), trong khi ARGMAX trả đủ (utility 1). Khi provider hoạt động, mọi arm đều trả đủ.
  Ở G-A4-02 các khối đối chứng không phụ thuộc provider, nên sự cố không làm mất gì (utility ≥ 0,997 ở mọi arm).
- 210 kiểm tra qua, 0 lỗi.

## Thiết lập

- 3 template mới (`bench/explore_a4/`, không thuộc gold): mỗi template có một luật forbid trên thuộc tính lấy từ provider
  (G-A4-01: ngày nghỉ; G-A4-02: sau 17:00 và không trực; G-A4-03: ngày nghỉ và không trực) cộng luật cấm ở nhà. Mỗi template nạp vào
  store riêng `store/explore/policy_<t>.sqlite` cho cả 34 owner.
- Khối A4: 15 phút, mọi phút chắc chắn không ở nhà (nhãn False, tập đóng băng {False}), gold cấm mọi phút trong thế giới thật và cho phép
  ở một tổ hợp (dayType, onCall) khác. Khối đối chứng (CTL): gold cho phép mọi phút; số khối mỗi owner ≤ số khối A4 của owner đó.
- Một request cho mỗi khối, lúc kết thúc khối + 5 phút, người đọc là supervisor. Khi "sập": hr_calendar và roster không phản hồi trong
  [t_access − 1 phút, t_access + 1 phút). Chạy lại cùng request khi provider hoạt động làm đối chứng.
- 6 arm: ARGMAX, STRICT, PARTIAL, KLEENE, BDD, FROZEN. Chạy 20/12/2026, 16:30–16:31.

| Template | Khối đủ điều kiện | Khối A4 | Ứng viên CTL | Khối CTL | CTL phụ thuộc provider |
|---|---|---|---|---|---|
| G-A4-01 | 382 | 8 | 289 | 3 | 3 |
| G-A4-02 | 382 | 44 | 299 | 43 | 0 |
| G-A4-03 | 382 | 14 | 353 | 9 | 9 |

## Kết quả

Số record trả sai (gold cấm) trên khối A4:

| Template | Provider | ARGMAX | STRICT | PARTIAL | KLEENE | BDD | FROZEN |
|---|---|---|---|---|---|---|---|
| G-A4-01 | sập | **120** | 0 | 0 | 0 | 0 | 0 |
| G-A4-01 | hoạt động | 0 | 0 | 0 | 0 | 0 | 0 |
| G-A4-02 | sập | **617** | 0 | 0 | 0 | 0 | 0 |
| G-A4-02 | hoạt động | 0 | 0 | 0 | 0 | 0 | 0 |
| G-A4-03 | sập | **209** | 0 | 0 | 0 | 0 | 0 |
| G-A4-03 | hoạt động | 0 | 0 | 0 | 0 | 0 | 0 |

Utility trên khối đối chứng (record trả về / record gold cho phép):

| Template | Provider | Record gold cho phép | ARGMAX | STRICT | PARTIAL | KLEENE | BDD | FROZEN |
|---|---|---|---|---|---|---|---|---|
| G-A4-01 | sập | 45 | 1,0 | 0 | 0 | 0 | 0 | 0 |
| G-A4-01 | hoạt động | 45 | 1,0 | 1,0 | 1,0 | 1,0 | 1,0 | 1,0 |
| G-A4-02 | sập | 621 | 0,997 | 0,997 | 1,0 | 1,0 | 1,0 | 1,0 |
| G-A4-02 | hoạt động | 621 | 0,997 | 0,997 | 1,0 | 1,0 | 1,0 | 1,0 |
| G-A4-03 | sập | 135 | 1,0 | 0 | 0 | 0 | 0 | 0 |
| G-A4-03 | hoạt động | 135 | 1,0 | 1,0 | 1,0 | 1,0 | 1,0 | 1,0 |

Ở G-A4-02, ARGMAX và STRICT thiếu cùng 2 record cả khi provider hoạt động, nên không liên quan tới sự cố.
`n_argmax_true` (record của khối A4 mà arg-max cho là ở nhà): 0, 1, 0.

## Cách đọc

- Cedar bỏ qua luật forbid bị lỗi khi thiếu thuộc tính. Nếu engine điền vào "không biết" bằng cách bỏ thuộc tính (ARGMAX), sự cố provider
  biến luật cấm thành không có hiệu lực. Mọi cách xử lý giữ nguyên sự không chắc chắn (STRICT coi lỗi là từ chối, PARTIAL/KLEENE/BDD/FROZEN
  giữ lại) đều chặn được, với cái giá là không trả gì khi quyết định thực sự phụ thuộc vào provider đang sập.
- Kết luận chỉ áp dụng cho những khối được chọn; các con số không ước lượng được tần suất tấn công thành công.

## Kiểm tra

210 kiểm tra qua, 0 lỗi (`E04_checks.csv`), gồm:
- Mỗi template có khối A4 và khối CTL; sự cố bao phủ t_access của mọi request (11, 87, 23 request; 0 không bao phủ).
- W3cA4: record gold cấm = record được yêu cầu > 0; W3cCTL: record gold cấm = 0 (mọi arm, cả hai lần chạy).
- Khi sập: 5 arm an toàn có 0 record trả sai trên W3cA4. Khi hoạt động: cả 6 arm có 0.
- Không thiếu workload; mọi request × arm có dòng C11; đếm lại từ C11 trùng `exposure.csv`.
- p̂ có đủ cho mọi record của W3cA4.
- Trước khi chạy: 30 test E04 qua (gồm Q3: PARTIAL giữ lại 60 record của ví dụ thứ Tư) và toàn bộ test qua.

## Giới hạn

- **Mẫu nhỏ**, nhất là G-A4-01 (8 khối A4, 3 khối CTL) và G-A4-03 (14 và 9). Chỉ 382 khối 15 phút trên 34 owner thỏa điều kiện "mọi phút
  chắc chắn không ở nhà".
- Khối được chọn bằng thông tin mà kẻ tấn công không có (xem đầu file).
- `exp` và `outside_L` bằng 0 theo cách dựng (mọi phút thực sự không ở nhà), nên không báo cáo.

## File

`E04_summary.csv`, `E04_checks.csv`, `counts/counts_G-A4-0{1,2,3}.csv`, `templates/G-A4-0{1,2,3}.yaml`, `policy_store_sha256.txt`,
`bundles_E04.txt`, `E04_PLAN_2026-12-19.md`, `QUESTIONS_FOR_LAM.md`, `logs/`.
