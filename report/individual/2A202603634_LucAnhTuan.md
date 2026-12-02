# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Lục Anh Tuấn
- MSSV: 2A202603634
- Repo: https://github.com/tuanvtxm6/K5-L3A-Track3-Day18-LucAnhTuan-2A202603634-MemorySystems4Agent
- Commit code đã chạy để tạo log: `ea03f5f` ("Implement memory lab CP1-CP5 and fix review findings"). Commit sau đó chỉ thêm log và báo cáo, không đổi code.
- Môi trường: Windows 11 Home, PowerShell 7, Python 3.13.5. Chạy offline, không có API key.
- Cài đặt và chạy, từ root repo:

```powershell
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py                      # FROZEN OK: 39/39
python lab/tools/test_lab.py lab/tests/autograder -q  # 27 passed  -> lab/results/pytest-core.txt
python lab/tools/test_lab.py lab/tests/student -q     # 25 passed  -> lab/results/pytest-student.txt
python lab/src/benchmark.py                           # -> lab/results/benchmark.txt (+ benchmark-run2.txt)
python lab/tools/test_lab.py -q                       # 72 passed (toàn bộ)
```

## Thiết kế CP1–CP3

### Ba lớp memory

| Lớp | Nằm ở đâu | Sống bao lâu | Agent dùng |
|---|---|---|---|
| Short-term (recent messages) | `CompactMemoryManager.state[thread_id]["messages"]` | Trong một thread, trên RAM | Baseline và Advanced |
| Summary (compact) | `state[thread_id]["summary"]`: dòng `Facts:` và tối đa 4 snippet | Trong một thread, trên RAM | Advanced |
| Persistent profile | `state/profiles/<user>/User.md` | Qua thread và qua instance mới | Advanced |

Baseline ([agent_baseline.py](../../lab/src/agent_baseline.py)) chỉ giữ `SessionState` theo `thread_id`. Câu trả lời dựa trên fact trích từ lịch sử của chính thread đó. Baseline không tạo `User.md` và `memory_file_size` luôn bằng 0.

Mỗi lượt, Advanced ([agent_advanced.py](../../lab/src/agent_advanced.py)) chạy theo thứ tự sau:

1. `extract_profile_updates`
2. `_update_profile`: đọc `User.md`, gộp fact, ghi lại file
3. `compact_memory.append(user)`
4. Đo prompt
5. Sinh câu trả lời từ hồ sơ **đọc lại từ đĩa**
6. `append(assistant)`
7. Cộng counter

Câu trả lời luôn lấy từ file, không lấy từ dict trên RAM, nên tạo instance mới với cùng `state_dir` vẫn nhớ.

### Estimator

`estimate_tokens` ([memory_store.py:30](../../lab/src/memory_store.py#L30)) tính `ceil(len(text.strip()) / 4)`. Chuỗi rỗng hoặc chỉ có khoảng trắng trả 0. Cả hai agent, compact manager và benchmark dùng chung hàm này.

### Hồ sơ `User.md` và bảo vệ đường dẫn

- Định dạng: `# User Profile` rồi đến các dòng `- key: value` theo `PROFILE_FIELDS`. Hàm đọc/ghi là `parse_profile_markdown` / `format_profile_markdown`.
- `path_for` ([memory_store.py:58](../../lab/src/memory_store.py#L58)):
  - Từ chối (`ValueError`) ID rỗng hoặc chứa `..`, `/`, `\`, `:`, NUL.
  - ID "sạch" (chỉ gồm chữ thường, số, `._-`, không kết thúc bằng dấu chấm, không phải tên thiết bị Windows như `con`, `nul`) dùng nguyên làm tên thư mục.
  - Mọi ID khác dùng `slug~sha256[:12]`. Ký tự `~` không bao giờ xuất hiện trong ID sạch nên hai nhóm không đụng nhau. Nhờ vậy `Alice` và `alice` có hai file riêng, kể cả trên Windows và macOS vốn không phân biệt hoa/thường.
  - Cuối cùng kiểm tra `resolve().is_relative_to(root)`.
- `edit_text` thay đúng một lần xuất hiện. Không thấy chuỗi cần tìm thì trả `False` và không ghi file.

### Trích fact, correction và lọc nhiễu

`extract_profile_updates` ([memory_store.py:486](../../lab/src/memory_store.py#L486)) xử lý từng câu theo thứ tự xuất hiện:

1. **Bỏ câu hỏi và yêu cầu nhắc lại.** Câu bị bỏ nếu kết thúc bằng `?`, chứa từ hỏi (`là gì`, `ở đâu`, `phải không`, `con gì`…) hoặc bắt đầu bằng `nhắc lại` / `tóm tắt`. Ngoại lệ: người dùng tự nhắc lại "cho chắc".
2. **Tách mệnh đề** theo `, ; :` và các liên từ `nhưng / chứ / dù / trong khi`. Một câu đính chính thường đặt giá trị cũ và giá trị mới ở hai mệnh đề khác nhau.
3. **Nơi ở** (`_extract_location_from_sentence`):
   - Bỏ mệnh đề phủ định hoặc nói về quá khứ (`không còn`, `lúc đầu`, `trước đó`, `chỉ là nơi`, `đừng lấy`…).
   - Bỏ mệnh đề chỉ việc ở tạm (`công tác`, `họp`, `hội thảo`, `du lịch`, `tuần sau`, `hôm qua`…).
   - Câu dạng `từ A sang B` lấy B.
   - Các trường hợp khác cần động từ cư trú (`ở / sống / chuyển / dọn`) đứng gần địa danh.
4. **Nghề** (`_extract_profession_from_sentence`):
   - Dạng khai báo rõ `nghề (nghiệp) … là X` được nhận ngay.
   - Các dạng `làm X`, `là X`, `chuyển sang X` chỉ được nhận khi X chứa từ chỉ nghề (engineer, kỹ sư, bác sĩ, analyst…). Riêng `làm việc` không tính.
   - Mệnh đề có `đùa`, `không còn`, `từng làm`, `nếu`, `hay là` bị bỏ.
5. **Tên, đồ uống, món ăn, thú cưng** dùng mẫu ngữ pháp chung: `tên mình là / gọi mình là`, `đồ uống yêu thích là`, `thích uống`, `món … yêu thích là`, `nuôi / có con + loài + tên`. Tên phải là các từ viết hoa liên tiếp. Mẫu tên không khớp `con mình tên…` và `bạn mình tên…`.
6. **Gộp và ghi đè** (`merge_fact`):
   - Trường đơn trị (tên, nơi ở, nghề, đồ uống, món ăn, thú cưng): giá trị mới nhất thắng. Đây chính là correction, và giá trị cũ bị thay hẳn trong `User.md` chứ không nằm cạnh giá trị mới.
   - `interests` gộp thêm, tối đa 6 mục, chỉ nhận mục có thuật ngữ kỹ thuật.
   - `response_style` gộp theo nhóm (độ dài / bullet / kiểu ví dụ), nên một câu chỉ nhắc lại một phần style không xóa các ý còn lại.

### Compact

`CompactMemoryManager.append` ([memory_store.py:660](../../lab/src/memory_store.py#L660)):

- **Khi nào nén:** khi `estimate(summary) + Σ estimate(messages)` vượt `threshold_tokens` và số message lớn hơn `keep_messages`. Khi đó giữ nguyên `keep_messages` message cuối, phần trước được nén.
- **Summary gồm:**
  - Dòng `Facts:` lấy từ `summary_facts`. Dict này **kế thừa** từ các lần nén trước và được cập nhật theo thứ tự thời gian, nên correction vẫn đúng.
  - Tối đa 4 snippet dài 90 ký tự, gộp với snippet của các lần nén trước.
  - Phần snippet bị cắt để tổng summary khoảng 450 ký tự. Dòng `Facts:` không bao giờ bị cắt.
- **Counter:** chỉ tăng khi thực sự có phần lịch sử cũ bị nén. Mỗi thread có state riêng.

## Hai bảng benchmark CP4

Nguồn: [lab/results/benchmark.txt](../../lab/results/benchmark.txt), chạy từ commit `ea03f5f`. Lần chạy thứ hai ([benchmark-run2.txt](../../lab/results/benchmark-run2.txt)) cho kết quả **giống hệt** từng con số.

**Standard** (10 conversation, 101 lượt, 14 câu recall):

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2534 | 11397 | 0.0000 | 1.00 | 0 | 0 |
| Advanced | 2738 | 19251 | 1.0000 | 5.00 | 346 | 0 |

**Long-Context Stress** (1 conversation, 16 lượt, 3 câu recall):

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2568 | 21635 | 0.0000 | 1.00 | 0 | 0 |
| Advanced | 2620 | 8323 | 1.0000 | 5.00 | 231 | 7 |

### Định nghĩa phép đo

- **Agent tokens only:** tổng `estimate(user) + estimate(assistant)` của mọi lượt ở mọi thread (training và recall). Lịch sử lặp lại không được cộng.
- **Prompt tokens processed:** tổng context thực sự đưa vào mỗi lượt. Chế độ offline không có system prompt.
  - Baseline: toàn bộ lịch sử thread cộng user hiện tại.
  - Advanced: `User.md` + summary + recent messages, trong đó user hiện tại được tính đúng một lần.
- **Recall:** chuẩn hóa NFC rồi `casefold()`. Đủ mọi chuỗi kỳ vọng được 1, có một phần được 0.5, không có gì được 0. Danh sách kỳ vọng rỗng được 0. Điểm của suite là trung bình các câu.
- **Response quality** (heuristic trong khoảng 0–5, **không** phải đánh giá ngữ nghĩa của model thật):
  - `Q = 4 × recall_points + c`
  - `c = 1` nếu câu trả lời không rỗng và không quá 500 ký tự, `c = 0.5` nếu dài hơn. Câu trả lời rỗng thì `Q = 0`.
  - Kết quả được kẹp trong [0, 5] rồi lấy trung bình.
  - Giới hạn: Baseline được 1.0 chỉ nhờ trả lời ngắn kiểu "chưa có thông tin", dù không nhớ gì. Thang này không bắt được câu trả lời đúng chuỗi nhưng sai ý.
- **Memory growth:** tổng `size(User.md)` sau trừ trước của các user trong suite. Baseline luôn bằng 0.
- **Compactions:** tổng số lần nén ở mọi thread của suite, kể cả thread recall.

### Giao thức

`run_agent_benchmark` ([benchmark.py:65](../../lab/src/benchmark.py#L65)):

- Mỗi agent của mỗi suite chạy với một `TemporaryDirectory` mới làm `state_dir`, và thư mục tự xóa khi xong. Vì vậy mỗi lần chạy đều bắt đầu sạch.
- Baseline và Advanced nhận cùng danh sách conversation theo cùng thứ tự.
- Mỗi conversation có một training thread. Ngay sau đó, mỗi câu recall được hỏi trong một thread mới riêng.
- Hồ sơ được giữ giữa các conversation trong cùng suite.
- Agent chỉ nhận chuỗi `question`. `expected_contains` chỉ được dùng trong hàm chấm điểm.

## Phân tích và test CP5

**Recall qua instance mới.** Advanced ghi fact ra `User.md` và mỗi lượt đọc lại từ đĩa. Test `test_cross_session_recall` dạy fact ở `session_1`, sau đó tạo **instance mới** và hỏi ở `session_2`: Advanced trả lời đúng, Baseline không. Trong benchmark, mọi câu recall đều ở thread mới nên Baseline đạt 0 ở cả hai suite. Đây là kết quả đúng thiết kế.

**Vì sao Advanced tốn prompt hơn ở hội thoại ngắn (Standard: 19251 so với 11397, tăng khoảng 69%).**

- Mỗi lượt của Advanced phải nạp thêm hồ sơ, khoảng 60–90 token khi hồ sơ đã đầy.
- Hội thoại Standard ngắn (khoảng 10 lượt, mỗi lượt khoảng 15–30 token), nên không thread nào vượt ngưỡng 600 token. Kết quả là 0 lần compact và phần profile hoàn toàn là chi phí thêm.
- Ở thread recall, Baseline chỉ xử lý câu hỏi, còn Advanced xử lý câu hỏi cộng hồ sơ. Đổi lại Advanced đạt recall 1.0 so với 0.0.
- Agent tokens only của Advanced cao hơn một chút (2738 so với 2534) vì câu trả lời có nhãn kèm fact.

**Compact ở thread dài (Stress: 8323 so với 21635, giảm khoảng 61.5%).**

- Mỗi lượt stress dài vài trăm token. Prompt của Baseline tăng gần như bậc hai theo số lượt vì lượt nào cũng gửi lại toàn bộ lịch sử.
- Advanced nén 7 lần. Từ khoảng lượt thứ 3 trở đi, mỗi lượt chỉ còn khoảng: profile (khoảng 60 token) + summary (dưới hoặc bằng khoảng 115 token) + 4 message gần nhất.
- Dòng `Facts:` vẫn giữ tên, nơi ở mới (Đà Nẵng), nghề và style. Ba câu recall đều đạt điểm tối đa.
- Phân biệt hai chỉ số: *agent tokens* (gần như bằng nhau giữa hai agent) đo lượng chữ người và bot trao đổi. *Prompt tokens* đo lượng model phải đọc, nên phản ánh chi phí và độ trễ thực tế hơn.

**Memory growth.** Hồ sơ tăng 346 byte (Standard, 1 user, 8 trường) và 231 byte (Stress, 5 trường). Hồ sơ dạng key-value nên tăng theo **số trường**, không theo số lượt. Riêng `interests` có giới hạn 6 mục. Nếu đổi sang lưu nguyên văn ghi chú thì file sẽ phình tuyến tính và cần cơ chế decay hoặc dọn dẹp.

**Rủi ro fact sai và giới hạn của heuristic.**

- Extractor dùng luật nên có thể ghi sai, hoặc bỏ sót cách diễn đạt chưa có trong luật (ví dụ địa danh nằm ngoài `KNOWN_LOCATIONS`, tên viết thường). Một fact sai đã vào `User.md` sẽ được trả lời mãi cho đến khi có câu đính chính.
- Danh sách từ "ở tạm" có thể chặn nhầm fact thật, ví dụ "mình ở Huế và hay đi họp online" sẽ không ghi Huế.
- Summary chỉ giữ 4 snippet, nên chi tiết hội thoại cũ không phải fact sẽ mất. Đây là đánh đổi có chủ ý để giảm prompt.
- Recall bằng so khớp chuỗi không kiểm tra ý nghĩa: câu trả lời liệt kê cả giá trị cũ và mới vẫn đủ điểm. Vì vậy các test correction kiểm tra thêm rằng giá trị cũ **không** xuất hiện.

### Test cá nhân

File [test_agents.py](../../lab/tests/student/test_agents.py) có 4 test bắt buộc:

1. `test_user_markdown_read_write_edit`: CRUD, `edit_text` trả True/False, file size.
2. `test_compact_trigger`: compact xảy ra, giữ đúng 2 message gần nhất, summary còn tên.
3. `test_cross_session_recall`: Advanced tạo lại instance vẫn nhớ, Baseline quên.
4. `test_compact_reduces_prompt_load_on_long_thread`: có compact và prompt của Advanced nhỏ hơn Baseline.

File [test_out_of_dataset.py](../../lab/tests/student/test_out_of_dataset.py) gồm các ca ngoài dataset, gồm 21 case khi tính cả tham số hóa:

- Diễn đạt khác: "Tên tôi là", "Gọi mình là", "Mình là kỹ sư dữ liệu", "chuyển từ frontend sang devops", "mèo tên Mướp", câu có dấu chấm cuối.
- Nhiễu: công tác, hội thảo, "làm việc ở quán cà phê", "con mình tên Bi", câu phủ định, câu hỏi.
- Kết hợp correction và chuyến công tác qua instance mới.
- Câu nhắc lại một phần style không xóa các ý style khác.
- `Alice` và `alice` không dùng chung file.
- Summary kế thừa fact qua nhiều lần nén.

Log: [pytest-core.txt](../../lab/results/pytest-core.txt) 27 passed, [pytest-student.txt](../../lab/results/pytest-student.txt) 25 passed.

### Lỗi đã tìm được và cách sửa

Khi review bản đầu, tôi phát hiện các lỗi dưới đây. Mỗi lỗi giờ có một test hồi quy trong `test_out_of_dataset.py`.

1. **Summary không kế thừa summary cũ.** Nếu phần tin nhắn cũ đem đi nén có fact mới, dòng `Facts:` tích lũy bị bỏ và summary trước bị thay hẳn. Kết quả là tên học ở lần nén 1 biến mất sau lần nén 2. Test cố định không bắt được lỗi này vì các tin nhắn đệm trong test không chứa fact. Cách sửa: thêm `summary_facts` và `summary_lines` lưu bền trong state của thread, gộp ở mỗi lần nén. Test: `test_summary_inherits_facts_when_new_chunk_also_has_facts`.
2. **Câu khai báo trực tiếp không được lưu.** "Đồ uống yêu thích là cà phê sữa đá." trả `{}` vì regex neo `$` không chấp nhận dấu chấm cuối câu. Lỗi này làm recall Standard chỉ đạt 0.93. Cách sửa: kết thúc mẫu bằng lookahead nhận cả dấu câu.
3. **Nhiễu thành fact.** "Tuần sau mình đi công tác ở Hà Nội" ghi `location=Hà Nội`. "Hôm nay mình làm việc ở quán cà phê…" ghi `profession=việc ở quán cà phê…`. Cách sửa: thêm danh sách từ chỉ việc ở tạm, và chỉ nhận nghề khi giá trị có từ chỉ nghề.
4. **Luật bám câu chữ dataset.** Bản đầu có `if "từ backend sang mlops": return "MLOps engineer"` và các mẫu chép nguyên câu dataset. Tất cả đã được thay bằng mẫu ngữ pháp chung.
5. **User ID khác hoa/thường dùng chung file trên Windows.** Đã sửa bằng cách tách không gian tên (`slug~hash`).

Sau khi sửa, recall Standard tăng từ 0.9286 lên 1.0. Bằng chứng là log benchmark ở commit `ea03f5f`.

## Bonus và tự đánh giá

Không thực hiện bonus B1–B3. `confidence_threshold` có trong config nhưng không được dùng. Live mode không được triển khai: nhánh `langchain_agent` vẫn để trống.

| Mã | Tối đa | Tự chấm | Ghi chú |
|---|---:|---:|---|
| C1 | 5 | 5 | Estimator dùng chung, test `cp1` pass |
| C2 | 10 | 10 | CRUD, cô lập user, chặn path traversal, phân biệt hoa/thường |
| C3 | 15 | 14 | Compact kế thừa fact. Snippet cũ bị bỏ dần, chỉ fact được giữ hẳn |
| C4 | 10 | 10 | Baseline quên ở thread mới, không tạo `User.md` |
| C5 | 15 | 15 | Recall qua instance mới, prompt gồm profile + summary + recent |
| C6 | 10 | 9 | Correction, nhiễu và tách user đúng. Extractor dùng luật nên vẫn sót cách diễn đạt lạ |
| C7 | 10 | 9 | Đủ 6 chỉ số. Quality heuristic còn thô (Baseline được 1.0 nhờ trả lời ngắn) |
| C8 | 10 | 10 | Giao thức đúng contract, chạy lại cho kết quả giống hệt |
| C9 | 5 | 5 | 4 test bắt buộc + 21 case ngoài dataset |
| C10 | 10 | 10 | Báo cáo + log |
| **Tổng** | **100** | **97** | Bonus: **0/10** |

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI:** Claude Code (Anthropic) được dùng để review bản đầu, chạy thử các ca ngoài dataset, sửa các lỗi ở mục "Lỗi đã tìm được", viết `test_out_of_dataset.py` và soạn nháp báo cáo này. Mọi số liệu trong báo cáo lấy từ log chạy thật trong `lab/results/`. Tôi đã chạy lại toàn bộ test (72 passed), `check_frozen.py` (OK) và chạy benchmark hai lần để đối chiếu.
- **Tài liệu:** đề bài trong `docs/` (contracts, RUBRIC, CHECKPOINTS, student_guide), helper `vi_text.py`.
- **Khó khăn:**
  - Tiếng Việt không có dấu hiệu hình thức rõ ràng để phân biệt fact bền vững với ngữ cảnh tạm thời. Cùng chữ "ở Hà Nội" có thể là nơi ở hoặc nơi đi họp, nên phải dựa vào mệnh đề và từ chỉ thời gian.
  - Cân bằng giữa luật đủ tổng quát và luật không bắt nhầm. Ví dụ nghề chỉ được nhận khi có từ chỉ nghề, đổi lại có thể bỏ sót những nghề không nằm trong danh sách.
  - Hướng mở rộng hợp lý: dùng LLM để trích fact kèm confidence (bonus B1), thay cho danh sách luật.
