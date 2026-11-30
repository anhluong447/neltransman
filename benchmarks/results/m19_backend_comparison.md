# M19 End-to-End Live Benchmark — Chrome Lens OCR + Gemini API (Key Rotation)

- **Configured Gemini keys:** `3` (loaded from `dotenv`, masked only)
- **Models priority:** `gemini-3.5-flash-lite, gemini-3-flash-preview, gemini-2.5-flash, gemini-3.1-flash-lite, gemini-2.5-flash-lite`
- **Default backend policy:** `agy_cli` remains default; `ocr_gemini_api` is opt-in via Settings.

| Page | Lang | Regions | Cold E2E (ms) | Cache Hit (ms) | Model Used | Status |
|---|---|---:|---:|---:|---|---|
| `hu_apothecary` | `hu` | 17/17 | 11795 | 312 (hit) | `gemini-3.5-flash-lite` | `complete` |
| `jp_vertical` | `ja` | 14/15 | 8827 | 6040 (partial-rerun) | `gemini-3.5-flash-lite` | `partial` |

**Cold E2E P50:** **10311 ms** | **Cache-hit P50:** **3176 ms**

### Live Vietnamese Sample — `hu_apothecary`
- `[1]` `HA TIPPELNEM KÉNE... TALÁN VALAMILYEN BETEGSEG...?` -> **Nếu phải đoán... có lẽ là một loại bệnh nào đó...?**
- `[2]` `HA EZ CSAK EGY TRONHARC LENNE, NEM LENNE OK ARRA, HOGY A HERCEGNŐ LEGYEN A CELPONT.` -> **Nếu đây chỉ là tranh giành ngai vàng, thì sẽ chẳng có lý do gì để nhắm vào công chúa cả.**
- `[3]` `EZ TÉNYLEG EGY ÁTOK LEHET!` -> **Đây thực sự có thể là một lời nguyền!**
- `[4]` `...LIHUA ES GYOKUYOU KEGYENCNÖ PALOTÁJÁT IS!` -> **...cả cung điện của Phi tần Lệ Hoa và Phi tần Ngọc Diệp nữa!**
- `[5]` `AZT HALLOTTAM, AZ UDVARI ORVOS MINDKETTŐJÜKET MEGLÁTOGATTA...` -> **Ta nghe nói ngự y đã đến thăm khám cho cả hai người họ...**
- `[6]` `VAGY A VERVONALUK LENNE A GOND...?` -> **Hay là có vấn đề với dòng máu của họ...?**
- `[7]` `MIVEL MÉG CSECSEMŐK, NEM VALÓSZÍNŰ, HOGY MERGET NYELTEK VOLNA.` -> **Vì vẫn còn là trẻ sơ sinh, nên không có chuyện chúng nuốt phải độc dược đâu.**
- `[8]` `AAAAGH!` -> **Áaaaa!**

### Live Vietnamese Sample — `jp_vertical`
- `[1]` `あたしって実家にいた時は万事を母さんにまかせっきりだったのね` -> **Hồi còn ở nhà bố mẹ đẻ, chuyện gì tớ cũng phó mặc cho mẹ hết cả.**
- `[2]` `働き者の母親を持つと娘はなーんもできなくなるって本当だなあ` -> **Quả nhiên có người mẹ đảm đang thì con gái chẳng làm được tích sự gì sất.**
- `[3]` `しかしいいバイトってなかなかめっかんないもんだちゃ･･･` -> **Mà việc làm thêm ngon nghẻ đâu có dễ kiếm thế chứ...**
- `[4]` `またパチンコやろうかな` -> **Hay là lại đi chơi pachinko nhỉ?**
- `[5]` `あ 麻美さんそれ` -> **À, Asami-san, cái đó là...**
- `[6]` `実家からの手紙…?` -> **Thư từ nhà gửi lên...?**
- `[7]` `たかだか炊飲器にこんなにも感激するなんて` -> **Không ngờ chỉ có mỗi cái nồi cơm điện mà lại cảm động đến thế này.**
- `[8]` `しかしあたしなんだってラーメンをおかずにしてるんだろう` -> **Mà sao mình lại ăn mì tôm với cơm làm món mặn thế nhỉ?**
