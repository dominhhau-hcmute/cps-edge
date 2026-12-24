# E07 — Kết quả: bảng hỗ trợ H3 trên W2

Chỉ phân tích file có sẵn trong bundle `20261126T211310-v0.2.0-rq3curves-confirm`; không chạy lại thí nghiệm nào. Đặc tả:
`E07_bang_ho_tro_H3_tren_W2.md`. Kế hoạch: `notes/explore/E07_PLAN_2026-12-20.md` (commit `62f7169`, trước khi chạy).

## Tóm tắt

- **Số của bài ra lại đúng.** `compare()` chạy lại từ `curves.csv` trùng `h3_owners.csv` của bundle ở từng dòng. Cột rò `exrp`:
  THR-TUNED 19 owner xác định, 12 ghép được, 7 không ghép được; trong 12: baseline trả nhiều hơn 4, bằng 6, ít hơn 2;
  p chính xác 0,375 (Holm 0,375). GEOFENCE 19 / 19 ghép được, p 0,0625 (Holm 0,125).
- **Luồng lọc:** 34 owner → 20 có P* khác rỗng dưới W2 → 19 có rò và utility xác định. 14 owner bị loại vì P* rỗng: dưới W2,
  gold không cho phép phút ở nhà nào của họ.
- **Phần lớn khác biệt là hòa.** THR: 6 trong 12 ghép được có hiệu 0; GEOFENCE: 13 trong 19. Trung vị hiệu bằng 0 ở cả hai so sánh.
- **Chiều ngược** (điểm vận hành của tập đóng băng làm mốc, phân tích thêm sau khi đã thấy kết quả): đường τ của THR, ở rò không cao
  hơn FROZEN ε = 0,01, trả nhiều hơn trung bình 3,4 điểm % trên 16 owner ghép được (p 0,158, Holm 0,316). GEOFENCE@main so trực tiếp
  với GEOFENCE-CP ε = 0,01: chỉ 8 owner có rò không cao hơn, 7 trong 8 hòa (p 1). Không bên nào trội rõ.
- Phán quyết H3 không đổi; mọi số chiều ngược là mô tả thêm.

## Luồng lọc (cột rò `exrp`)

| Bước | THR-TUNED@main vs đường ε FROZEN | GEOFENCE@main vs đường ε GEOFENCE-CP | Lý do loại |
|---|---|---|---|
| 1 owner xác nhận | 34 | 34 | |
| 2 có dòng baseline | 34 | 34 | |
| 3 P* khác rỗng | 20 | 20 | P* rỗng dưới W2 |
| 4 rò và utility xác định | 19 | 19 | rò hoặc utility không xác định |
| 5 ghép được | 12 | 19 | không có điểm trên đường cong ở rò ≤ rò baseline (tính là baseline thắng) |
| 6a baseline trả nhiều hơn | 4 | 5 | |
| 6b bằng | 6 | 13 | |
| 6c baseline trả ít hơn | 2 | 1 | |
| Tỉ lệ baseline thắng (quy tắc H3: (6a + không ghép) / bước 4) | 11 / 19 = 0,58 | 5 / 19 = 0,26 | |

Cột `exrp_unconsented`: THR 15 ghép được (p 0,328); GEOFENCE như trên (p 0,0625). Đầy đủ: `E07_flow.csv`, `E07_owners.csv`.

## Kiểm định (sign-flip hai phía chính xác, liệt kê đủ 2^n dấu)

`diff` chiều xuôi = đường cong của tập đóng băng − baseline (âm: baseline trả nhiều hơn). `diff` chiều ngược = đường cong / điểm của
đối thủ − điểm vận hành của tập đóng băng (dương: THR hoặc GEOFENCE trả nhiều hơn).

| So sánh | Chiều | Rò | Ghép được | Khác 0 | Hiệu trung bình | Trung vị | p | Holm (họ) |
|---|---|---|---|---|---|---|---|---|
| THR-TUNED | xuôi | exrp | 12 | 6 | −0,029 | 0 | 0,375 | 0,375 (forward_exrp) |
| GEOFENCE | xuôi | exrp | 19 | 6 | −0,018 | 0 | 0,0625 | 0,125 (forward_exrp) |
| THR-TUNED | xuôi | exrp_unconsented | 15 | 7 | −0,024 | 0 | 0,328 | 0,328 |
| GEOFENCE | xuôi | exrp_unconsented | 19 | 6 | −0,018 | 0 | 0,0625 | 0,125 |
| Đường τ THR vs FROZEN ε0,01 | ngược | exrp | 16 | 10 | +0,034 | +0,003 | 0,158 | 0,316 (reverse_exrp) |
| GEOFENCE@main vs GEOFENCE-CP ε0,01 | ngược | exrp | 8 | 1 | +0,010 | 0 | 1 | 1 |
| Đường τ THR vs FROZEN ε0,01 | ngược | exrp_unconsented | 17 | 10 | +0,032 | +0,003 | 0,158 | 0,25 |
| GEOFENCE@main vs GEOFENCE-CP ε0,01 | ngược | exrp_unconsented | 16 | 4 | +0,023 | 0 | 0,125 | 0,25 |
| THR-TUNED@main vs FROZEN ε0,01 (trực tiếp) | mô tả | exrp | 12 | 7 | −0,013 | 0 | 0,328 | – |
| THR-TUNED@main vs FROZEN ε0,01 (trực tiếp) | mô tả | exrp_unconsented | 13 | 8 | +0,00002 | 0 | 1 | – |

Mọi n ≤ 20 nên mọi p là chính xác. Kiểm tra: p chính xác lệch p Monte Carlo (200.000 lần) dưới 0,01 ở mọi dòng chiều xuôi.

**Cách đọc:** "chính xác" nghĩa là liệt kê đủ các tổ hợp dấu trên các hiệu đã quan sát. Điểm của đường cong là điểm **tốt nhất** theo
từng owner, nên chiều xuôi nghiêng về đường cong của tập đóng băng, còn chiều ngược nghiêng về baseline. Vì vậy cần đọc hiệu trung bình,
số hòa và quy tắc đa số bên cạnh p.

## Kiểm tra

14 kiểm tra qua, 0 lỗi (`E07_checks.csv`): đầu vào (`errors` rỗng, `records_differing` = 0, không có `outside_L_unconsented`,
578 dòng = 34 × 17, không trùng); `compare()` = `h3_owners.csv`; luồng lọc và p / Holm của cột `exrp` bằng số trong bài;
p chính xác gần p Monte Carlo. 8 test của `tests/test_explore_e07.py` qua (p([1, 1, 1]) = 0,25; p([1, −1]) = 1; …).

## File

`E07_flow.csv`, `E07_owners.csv`, `E07_reverse.csv` (dòng đầu ghi quy ước dấu), `E07_tests.csv`, `E07_checks.csv`,
`E07_curves_pooled.png` (utility gộp theo rò gộp không có sự đồng ý, mọi điểm của các đường cong và hai baseline), kế hoạch.
