# E06 — Kết quả: độ chính xác GPS, nhãn lenient và nhãn gốc

Phân tích khám phá, không thay đổi giả thuyết nào. Đặc tả: `E06_nhan_goc_va_do_chinh_xac_GPS.md`. Kế hoạch:
`notes/explore/E06_PLAN_2026-12-20.md` (commit `747c66b` trước khi chạy E06a/E06b; mục dữ liệu E06c thêm sau khi tải file,
trước khi chạy E06c).

## Tóm tắt

- **E06a (độ chính xác GPS giả định 20–200 m): GEOFENCE gần như không nhạy với biên giả định.** L giảm từ 2.688 xuống 2.579
  (13,4 % → 12,9 % phút ở nhà), số phút lộ trên W3a từ 386 xuống 358, tiện ích W2 từ 0,972 đến 0,976. Ở mọi mức, `outside_L` = 0 và
  L của GEOFENCE lớn hơn nhiều so với `aci` (183, tức 0,9 %).
- **E06b (nhãn lenient, model và ACI hiệu chỉnh lại): L giảm từ 183 xuống 125** (0,92 % → 0,63 %). FROZEN trên W1 và W3a lộ 37 phút
  thay vì 58; `outside_L` = 0. Cách gán nhãn chặt của bài không làm kết quả đẹp hơn; nếu có thì ngược lại.
- **E06c (nhãn gốc do người dùng tự báo, trước khi chỉnh theo khoảng cách):** trên 14.254 phút test nhãn gốc ghi "ở nhà", tỉ lệ tập
  không chứa "ở nhà" là `aci` 0,9 %, `mondrian_geo` 4,2 %, `threshold` 7,0 %, `geofence_a50` 9,2 %.
- Kiểm tra tái lập đúng: `geofence_a50` và `mondrian_geo` dựng lại trùng bản xác nhận theo từng record; GEOFENCE a50 với code hiện tại trùng
  bundle RQ1/RQ3 xác nhận; dòng strict của E06b ra đúng L = 183 / 19.988. Tổng 24 kiểm tra qua (E06a 15, E06b 4, E06c 5) cùng các bước
  dừng trong `e06a_check.py`.

## E06a — độ chính xác GPS giả định

`--acc` là biên giả định trong luật lập tập (bán kính nhà vẫn học từ dữ liệu); E06a đo độ nhạy theo biên này, không đo sai số thật của
cảm biến. Tập dựng trên bản sao `data_explore_geo/` (chỉ truth và tọa độ), không ghi vào thư mục của bản xác nhận.

| Độ chính xác | Owner | Phút ở nhà | L | L / phút ở nhà | Tỉ lệ tập {False} | Lộ W3a | Ngoài L (W3a) | Tiện ích W2 (COST) |
|---|---|---|---|---|---|---|---|---|
| 20 m | 34 | 19.988 | 2.688 | 13,4 % | 45,4 % | 386 | 0 | 0,972 |
| **50 m (bài)** | 34 | 19.988 | 2.597 | 13,0 % | 45,0 % | 363 | 0 | 0,975 |
| 100 m | 34 | 19.988 | 2.579 | 12,9 % | 44,9 % | 358 | 0 | 0,975 |
| 200 m | 34 | 19.988 | 2.579 | 12,9 % | 43,9 % | 358 | 0 | 0,976 |

- Đủ 34 owner ở cả bốn mức; 6 owner không học được vùng nhà (mọi tập đầy đủ); trung bình 19,3 % phút test không có điểm GPS.
- 100 m và 200 m cho cùng L: ở các mức này, các phút ở nhà nằm trong {False} đều cách xa vùng nhà hơn biên.

## E06b — nhãn lenient

Hai luật có cùng phút dương, chỉ khác phút âm (lenient giữ thêm các `atHome = 0` không đi kèm nhãn vị trí khác). Model, calibration và
cập nhật ACI được làm lại trên nhãn lenient; kết quả là hiệu ứng gộp của cả ba.

| Luật nhãn | Phút test | Phút ở nhà | L | L / phút ở nhà | Phút âm mới (6.998): tập {False} | Phút âm chung (12.086): tập {False} |
|---|---|---|---|---|---|---|
| strict (bài) | 43.243 | 19.988 | 183 | 0,92 % | 2.986 | 8.114 |
| lenient | 43.243 | 19.988 | 125 | 0,63 % | 3.138 | 8.313 |

RQ1 FROZEN chấm bằng nhãn lenient (cùng yêu cầu): W1 lộ 37, W3a lộ 37, `outside_L` = 0 (bản xác nhận: 58 và 58).
Độ phủ lớp "ở nhà" = 1 − L / phút ở nhà: 99,08 % (strict), 99,37 % (lenient). Số theo owner: `E06b_lenient.csv`.

## E06c — nhãn gốc

Nguồn: `ExtraSensory.per_uuid_original_labels.zip` trên trang ExtraSensory (60 file `csv.gz`, nhãn "có báo / không báo", trước khi
làm sạch). "Ở nhà" = `original_label:AT_HOME` = 1. Ghép thời gian lặp lại đúng các bước của `prepare_user`.

| Phương pháp | Phút test nhãn gốc ghi "ở nhà" | Tập không chứa "ở nhà" | Tỉ lệ bỏ sót |
|---|---|---|---|
| aci | 14.254 | 124 | 0,9 % |
| mondrian_geo | 14.254 | 597 | 4,2 % |
| threshold | 14.254 | 1.001 | 7,0 % |
| geofence_a50 | 14.254 | 1.316 | 9,2 % |

- Ghép: 208.285 dòng nhãn gốc của 34 owner; 201.263 ghép được; 7.022 (3,4 %) không ghép được vì phút đó đã bị loại lúc chuẩn bị dữ liệu
  (DST hoặc trùng), 0 dòng thiếu trong dữ liệu cảm biến. Thời gian ghép trùng 100 % với truth, múi giờ trùng `owners.csv`.
- 13.640 trên 14.254 phút nhãn gốc "ở nhà" (95,7 %) cũng là "ở nhà" sau xử lý; ngược lại, 13.640 trên 19.988 phút đã xử lý "ở nhà"
  (68,2 %) được người dùng tự báo.
- **Cách đọc:** đây là tỉ lệ bỏ sót trên các phút nhãn gốc ghi "ở nhà", không phải so sánh công bằng giữa các phương pháp. `aci`,
  `threshold`, `mondrian_geo` được học hoặc hiệu chỉnh trên nhãn đã xử lý; chỉ `geofence_a50` không dùng nhãn. Nhãn gốc chỉ có phía
  dương nên không đo được báo động nhầm.

## Kiểm tra

- E06a (`E06a_prepare_checks.csv`, `E06a_checks.csv`, 15 qua): cùng danh sách owner ở 4 mức; số file = số owner; `geofence_a50` và
  `mondrian_geo` dựng lại trùng bản xác nhận theo `record_id`; store mới đủ owner và record; n_H và L khớp `L_per_owner.csv`;
  `outside_L` = 0 ở mọi mức; GEOFENCE a50 (RQ1 W1/W3a, RQ3 COST) trùng hai bundle xác nhận theo từng owner. Mã băm thư mục
  `data/annotations/mondrian_geo` và `geofence_a50` không đổi trước và sau khi chạy.
- E06b (`E06b_checks.csv`, 4 qua): đủ 34 owner; phút test trùng nhau; phút dương trùng nhau; L strict = 183 / 19.988 của bundle xác nhận.
- E06c (`E06c_checks.csv`, 5 qua): như trên.

## Giới hạn

- E06a đo độ nhạy theo biên giả định, không theo sai số GPS thật (ExtraSensory không có độ chính xác từng điểm).
- E06b không tách riêng tác động của model, calibration và cập nhật ACI.
- E06c chỉ đo phía dương; ba trong bốn phương pháp đã thấy nhãn đã xử lý.
- Bundle `m6geo-a*-confirm` và `m6calib-…-confirm` mang chữ "confirm" trong tên vì lệnh `device` không nhận tên giai đoạn; đây là các lần
  chạy khám phá của E06.

## File

`E06a_summary.csv`, `E06a_checks.csv`, `E06a_prepare_checks.csv`, `E06b_lenient.csv`, `E06b_checks.csv`, `E06c_original.csv`,
`E06c_map.csv`, `E06c_checks.csv`, `coverage/` (bảng độ phủ geofence và lenient), `hash_*.txt`, `bundles_E06.txt`, kế hoạch, `logs/`.
Bundle (giữ trên máy lab): `20261220T171958/172004/172011/172017-v0.2.0-m6geo-a{20,50,100,200}-confirm`,
`20261220T172041 … 172324-v0.2.0-rq{1,3}-explore-e06a-a{20,50,100,200}`, `20261220T172706-v0.2.0-rq1-explore-e06b`.
**Không gửi:** `20261220T172336-v0.2.0-m6calib-aci-g0.005-hgb_select-confirm` (chép đặc trưng và tọa độ vào `inputs/`),
`data_explore_geo/`, file nhãn gốc.
