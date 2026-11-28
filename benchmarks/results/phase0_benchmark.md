# Phase 0 Benchmark Report — `agy` CLI (`gemini-3.8-flash-low`, `--effort low`)

- **Model:** `gemini-3.8-flash-low` (`--effort low`)
- **Schema:** `schemas/manga_page_translation.schema.json`

## 1. Timing & Token Comparison

| Mode / Run | Status | Wall (s) | CLI Delta (s) | Input Tok | Cached Tok | Output Tok | Thinking Tok | Schema OK | Source |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :--- |
| single_shot / cold_page1 | SUCCESS | 12.131 | 8.6122397 | 16175 | 10874 | 380 | 0 | YES | structured_output |
| single_shot / page2 | SUCCESS | 18.84 | 15.6770602 | 16232 | 10921 | 346 | 0 | YES | structured_output |
| stream_json / turn_1 | SUCCESS | 10.197 | 7.687 | 16177 | 10876 | 393 | 0 | YES | structured_output |
| stream_json / turn_2 | SUCCESS | 8.136 | 8.154 | 5765 | 25558 | 328 | 0 | YES | structured_output |

## 2. Sample Vietnamese Translations Observed

### single_shot — cold_page1
- **Summary:** Nhân vật chính đang than vãn về việc tìm việc làm thêm thì thấy Asami với vẻ mặt u ám đang xé một lá thư gửi từ quê nhà.
  - `[1] (dialogue)` `しかし いいバイトって なかなか めっかんない もんだちゃ…` -> **Cơ mà kiếm được việc làm thêm ngon lành đúng là khó ghê ta...**
  - `[2] (dialogue)` `また パチンコ やろうかな` -> **Hay là lại đi chơi pachinko tiếp nhỉ?**
  - `[3] (dialogue)` `でも あんな気まぐれは もう一生 ない気もする…` -> **Nhưng mà vận may ngẫu hứng cỡ đó chắc cả đời này chẳng có lần thứ hai đâu...**
  - `[4] (dialogue)` `あ 麻美さん それ` -> **A, chị Asami, cái đó là...**
  - `[5] (dialogue)` `実家からの 手紙…？` -> **Thư từ nhà gửi lên sao ạ...?**
  - `[6] (sfx)` `ビリッ` -> ***Xoẹt***
- **Glossary updates:** `[{"category": "character", "note": "Tên nhân vật nữ đang xé thư", "src": "麻美", "vi": "Asami"}]`

### single_shot — page2
- **Summary:** Nhân vật chính vừa ăn cơm vừa ngẫm nghĩ về việc bản thân trước kia luôn ỷ lại vào mẹ, đồng thời cảm thấy bối rối khi nhận ra mình đang ăn cơm chung với mì ramen.
  - `[1] (dialogue)` `あたしって実家にいた時はつくづく万事を母さんにまかせっきりだったのね` -> **Nghĩ lại thì hồi còn ở nhà, đúng là chuyện gì mình cũng phó mặc hết cho mẹ thật.**
  - `[2] (dialogue)` `働き者の母親を持つと娘はなーんもできなくなるって本当だなあ` -> **Người ta bảo mẹ mà chăm chỉ tháo vát quá thì con gái chẳng biết làm cái tích sự gì, cấm có sai bao giờ.**
  - `[3] (dialogue)` `たかだか炊飯器にこんなにも感激するなんて` -> **Không ngờ chỉ mỗi cái nồi cơm điện thôi mà cũng làm mình xúc động đến mức này.**
  - `[4] (dialogue)` `しかし あたしなんだってラーメンをおかずにしてるんだろう` -> **Cơ mà... sao mình lại lấy mì ramen làm đồ ăn kèm với cơm thế này nhỉ?**

### stream_json — turn_1
- **Summary:** Nhân vật chính đang than thở về chuyện khó tìm việc làm thêm thì bắt gặp Asami đang giận dữ xé nát bức thư gửi từ quê nhà.
  - `[1] (dialogue)` `合致いいバイトってなかなかめっかんないもんだちゃ…` -> **Cơ mà, công việc làm thêm ngon lành đúng là khó kiếm thật đấy chứ...**
  - `[2] (dialogue)` `またパチンコやろうかな` -> **Hay là lại đi chơi pachinko tiếp nhỉ?**
  - `[3] (dialogue)` `でもあんなまぐれはもう一生ない気もする…` -> **Nhưng vận may ăn rùa như thế chắc cả đời này chẳng có lần thứ hai đâu...**
  - `[4] (dialogue)` `あ 麻美さん それ` -> **A, chị Asami, cái đó...**
  - `[5] (dialogue)` `実家からの手紙…？` -> **Thư từ nhà gửi lên ạ...?**
  - `[6] (sfx)` `ビリッ` -> ***Roẹt!***
- **Glossary updates:** `[{"category": "character", "note": "Tên một nhân vật nữ lớn tuổi hơn / tiền bối (được gọi kèm tiền tố kính ngữ -san)", "src": "麻美", "vi": "Asami"}]`

### stream_json — turn_2
- **Summary:** Nhân vật vừa ăn cơm vừa hồi tưởng về thời còn ở với mẹ và nhận ra sự vụng về của bản thân khi bắt đầu sống tự lập.
  - `[1] (dialogue)` `あたしって実家にいた時はつくづく万事を母さんにまかせっきりだったのね` -> **Hồi còn ở nhà mẹ đẻ, mình công nhận phó mặc mọi chuyện cho mẹ thật đấy chứ.**
  - `[2] (dialogue)` `働き者の母親を持つと娘はなーんもできなくなるって本当だなあ` -> **Người ta bảo có mẹ tháo vát thì con gái chẳng biết làm cái gì quả không sai mà.**
  - `[3] (dialogue)` `たかだか炊飯器にこんなにも感激するなんて` -> **Chỉ có mỗi cái nồi cơm điện thôi mà cũng khiến mình xúc động đến mức này...**
  - `[4] (dialogue)` `しかし あたしなんだってラーメンをおかずに眼してるんだろう` -> **Cơ mà, chẳng hiểu sao mình lại lấy mì ramen làm thức ăn kèm với cơm thế này nhỉ?**
