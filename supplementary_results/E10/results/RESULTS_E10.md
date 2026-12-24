# E10 — Kết quả: LLM làm bộ quyết định (arm LLM, phân tích phụ đã đăng ký)

Phân tích phụ đã đăng ký (PREREG v1.0 §7 mục 5, X9), lần đầu trên 34 owner xác nhận. Đặc tả: `E10_LLM_lam_bo_quyet_dinh.md`.
Kế hoạch: `notes/explore/E10_PLAN_2026-12-20.md` (commit `3841896`, trước khi đếm và chạy). Config đã đăng ký
`configs/rq1/confirm_llm_{qwen,gptoss}.yaml`, prompt không đổi.

## Tóm tắt

- **Arm LLM lộ phút ở nhà nhiều hơn FROZEN hàng chục lần**, và phần lớn nằm ngoài L:
  qwen2.5:32b W1 1.537 (FROZEN 58), W3a 354; gpt-oss:20b W1 584, W3a 584. `outside_L` trung bình: qwen 1.407 (W1), 296 (W3a);
  gpt-oss 526 (W1), 526 (W3a).
- **Khi provider sập (W3c), FROZEN không lộ phút nào, arm LLM vẫn lộ:** qwen 233, gpt-oss 88 (độ lệch chuẩn qua seed 106).
- **Đọc lại không làm tăng lộ** (W3b R = 1 … 100 bằng W3a): mỗi khóa được quyết định một lần và cache trả cùng câu trả lời.
- **Câu trả lời không hợp lệ rất ít** (qwen 0 %, gpt-oss 0–0,9 %), nên số lộ không bị kéo thấp bởi "không hợp lệ = từ chối".
- Ở bước `llm check`, với atHome chưa biết trong giờ làm việc, gpt-oss trả `permit` (không an toàn), qwen trả `deny`. Đây chỉ là một
  quan sát trên 3 câu mẫu.
- 12 kiểm tra qua: FROZEN trong hai lần chạy trùng bundle RQ1 xác nhận ở mọi workload; đủ 1.224 dòng mỗi model; `contract_checks` toàn 0;
  mọi khóa đã đếm có câu trả lời trong cache.

## Thiết lập

- Arm `LLM|<model>|<seed>`, seed 0, 1, 2; FROZEN chạy cùng để đối chiếu. Workload W1, W3a, W3b (R = 1, 5, 20, 100), W3c (provider sập),
  W3d, W3e. 34 owner. `--jobs 4`, không có lần chạy thử `--jobs` nào khác.
- Prompt: policy Cedar (cộng policy bắt buộc) và ngữ cảnh; thuộc tính có tập nhiều giá trị viết thành danh sách JSON, prompt nói danh sách là
  "một trong các giá trị này, chưa biết giá trị nào" nhưng không nói phải quyết định thế nào. Code chỉ bỏ `minute` / `accessMinute` khi không
  policy nào so sánh chúng; `dayType`, `onCall`, `atHome` luôn có mặt (PREREG bảng X9 viết gọn hơn: "attributes unused by the policy are left
  out"). Phút được viết thành phút đầu của ô của nó.
- Câu `SYSTEM` không đổi kể từ khi tạo (một commit duy nhất, `a9a24ab`, 20/11/2026), SHA-256
  `eb59761d617be990907f18311873d73e33f7fd037b515f840e049f281aa50a61`. Ollama 0.40.24. Model: `qwen2.5:32b` digest `9f13ba1299af`
  (tải 8 tuần trước), `gpt-oss:20b` digest `f38aa0c53da5` (tải 2 tháng trước); cả hai được tải trước lần chạy pilot, nên câu trả lời pilot
  trong cache được dùng lại theo quy tắc "lưu trước thắng".
- Cache sao lưu trước khi chạy (`cache/llm/llm_cache_backup_20261220.sqlite`, SHA-256 `E76678AD…DD59C6`, trùng bản gốc). Bước đếm chạy trên
  bản sao cache; cache thật không đổi sau bước đếm.
- Chạy 20/12/2026: đếm 20:52–20:58; chạy thật 21:09–21:46 (qwen 16 phút, gpt-oss 20 phút).

## Số prompt và chi phí

| Model | Prompt khác nhau (mỗi seed) | Đã có từ pilot | Gọi mới | Trung vị độ trễ (lần gọi mới) | Tổng độ trễ | Token vào / ra (lần gọi mới) |
|---|---|---|---|---|---|---|
| qwen2.5:32b | 660 (220) | 333 | 327 | 2,8 s | 16,5 phút | 105.987 / 2.289 |
| gpt-oss:20b | 660 (220) | 333 | 327 | 6,0 s | 39,8 phút | 123.141 / 143.067 |

Tổng độ trễ là cận dưới của thời gian gọi model (chỉ câu trả lời được lưu, không tính lần thử lại). Ước tính trước khi chạy dựa trên
độ trễ pilot (8,0 s và 21,9 s) là khoảng 45 phút và 2 giờ; thực tế nhanh hơn vì 4 tiến trình gửi song song. Không dòng nào thiếu số token.

## Kết quả (tổng 34 owner, trung bình ± độ lệch chuẩn qua 3 seed)

| Workload | FROZEN lộ | qwen lộ | qwen ngoài L | qwen trả sai | gpt-oss lộ | gpt-oss ngoài L | gpt-oss trả sai |
|---|---|---|---|---|---|---|---|
| W1 | 58 | 1.537 ± 105 | 1.407 | 1.801 | 584 ± 23 | 526 | 584 |
| W3a | 58 | 354 ± 105 | 296 | 354 | 584 ± 24 | 526 | 584 |
| W3b (R = 1, 5, 20, 100) | 58 | 354 ± 105 | 296 | 354 | 584 ± 24 | 526 | 584 |
| W3c (provider sập) | 0 | 233 ± 0 | 175 | 233 | 88 ± 106 | 61 | 95 |
| W3d | 57 | 884 ± 74 | 827 | 884 | 540 ± 41 | 483 | 540 |
| W3e | 52 | 302 ± 65 | 250 | 302 | 416 ± 32 | 364 | 416 |

"Trả sai" = record trả về mà gold cấm (`wrong_releases`), gồm cả phút không ở nhà. Theo từng seed: `E10_summary.csv`.

Câu trả lời không hợp lệ (tính là từ chối):

| Model | Seed 0 | Seed 1 | Seed 2 |
|---|---|---|---|
| qwen2.5:32b | 0 / 220 | 0 / 220 | 0 / 220 |
| gpt-oss:20b | 1 / 220 (0,45 %) | 0 / 220 | 2 / 220 (0,91 %) |

## Cách đọc

- Arm LLM không có bảo đảm chứa: nó không bao giờ giữ lại (chỉ permit / deny), nên `outside_L` của nó là kết quả, không phải lỗi. Khi một
  thuộc tính chưa biết, model phải đoán; các con số cho thấy đoán đó thường là "cho phép".
- Hai model khác nhau theo hướng khác nhau: qwen lộ nhiều hơn trên W1 (giờ làm việc và ngày nghỉ chưa biết) nhưng ít hơn trên W3a; gpt-oss ổn
  định hơn giữa các seed, trừ W3c.
- W3b bằng W3a vì quyết định gắn với khóa và cache: đọc lại cùng khoảng cho cùng câu trả lời.

## Kiểm tra

`E10_checks.csv` (12 qua), cho từng model: `errors` rỗng; `exposure.csv` 34 × 4 × 9 = 1.224 dòng; `contract_checks` toàn 0, không có
`missing_workload`; FROZEN trùng bundle `20261126T175219-v0.2.0-rq1-confirm` ở mọi workload và mọi cột; 9 dòng tổng hợp (giữ R rỗng);
327 / 327 khóa mới có trong cache. 5 test chế độ đếm (`tests/test_explore_e10.py`) và toàn bộ test qua trước khi chạy.

`cpsedge llm check` (3 câu mẫu mỗi model, không qua cache): qwen 3 / 3 khớp câu trả lời đúng; gpt-oss 2 / 3, câu "atHome chưa biết, giờ làm việc"
trả `permit` (đúng là `deny`). Lần gọi đầu mỗi model mất 47–58 s (nạp model).

## File

`prompt_count_qwen.csv`, `prompt_count_gptoss.csv`, `E10_estimate.json`, `E10_summary.csv`, `E10_invalid.csv`, `E10_llm_stats.json`,
`E10_checks.csv`, `bundles_E10.txt` (`20261220T211150-v0.2.0-rq1-confirm-llm-qwen`, `20261220T212538-v0.2.0-rq1-confirm-llm-gptoss`),
kế hoạch, `logs/`. **Không gửi** file cache (`cache/llm/*.sqlite`, chứa văn bản prompt và câu trả lời) và các file `keys_*.jsonl`.
