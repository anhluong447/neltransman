# M17 Live Chrome Lens OCR Benchmark

| Page | Size | Regions | Lens Segments | Mapped Non-Empty | Lang | Detect (ms) | OCR (ms) |
|---|---|---:|---:|---:|---|---:|---:|
| `hu_double_bubble` | 953x1373 | 17 | 92 | 17/17 | `hu` | 1302 | 8398 |
| `jp_vertical_sample` | 1654x1170 | 15 | 112 | 14/15 | `ja` | 534 | 2272 |


### Sample OCR Regions — `hu_double_bubble`
- `r1` (`ok`): `HA TIPPELNEM KÉNE... TALÁN VALAMILYEN BETEGSEG...?`
- `r2` (`ok`): `HA EZ CSAK EGY TRONHARC LENNE, NEM LENNE OK ARRA, HOGY A HERCEGNŐ LEGYEN A CELPONT.`
- `r3` (`ok`): `EZ TÉNYLEG EGY ÁTOK LEHET!`
- `r4` (`ok`): `...LIHUA ES GYOKUYOU KEGYENCNÖ PALOTÁJÁT IS!`
- `r5` (`ok`): `AZT HALLOTTAM, AZ UDVARI ORVOS MINDKETTŐJÜKET MEGLÁTOGATTA...`
- `r6` (`ok`): `VAGY A VERVONALUK LENNE A GOND...?`
- `r7` (`ok`): `MIVEL MÉG CSECSEMŐK, NEM VALÓSZÍNŰ, HOGY MERGET NYELTEK VOLNA.`
- `r8` (`ok`): `AAAAGH!`
- `r9` (`ok`): `JA PERSZE. MINTHA AZ ÁTKOK VALÓBAN LÉTEZNÉNEK.`
- `r10` (`ok`): `UM...`
- `r11` (`ok`): `TUDOD`
- `r12` (`ok`): `NEM TUDOM PONTOSAN...`
- `r13` (`ok`): `...HOGYAN HALT MEG AZ ELŐZŐ CSÁSZÁR?`
- `r14` (`ok`): `ÉS MOST VALAMI HASONLÓ TÖRTÉNIK MEGINT...`
- `r15` (`ok`): `...DE ÚGY HALLOTTAM, HOGY AZ Ö URALKODÁSA ALATT MINDENKI EGYRE GYENGÉBB ÉS GYENGÉBB LETT.`
- `r16` (`ok`): `ÁLLÍTÓLAG LIHUA KEGYENCNŐ ÁLLAPOTA A SÚLYOSABB A KETTŐ KÖZÜL.`
- `r17` (`ok`): `TEHÁT MAGA LIHUA KEGYENCNŐ IS BETEG?`

### Sample OCR Regions — `jp_vertical_sample`
- `r1` (`ok`): `あたしって実家にいた時は万事を母さんにまかせっきりだったのね`
- `r2` (`ok`): `働き者の母親を持つと娘はなーんもできなくなるって本当だなあ`
- `r3` (`ok`): `しかしいいバイトってなかなかめっかんないもんだちゃ･･･`
- `r4` (`ok`): `またパチンコやろうかな`
- `r5` (`ok`): `あ 麻美さんそれ`
- `r6` (`ok`): `実家からの手紙…?`
- `r7` (`ok`): `たかだか炊飲器にこんなにも感激するなんて`
- `r8` (`ok`): `しかしあたしなんだってラーメンをおかずにしてるんだろう`
- `r9` (`ok`): `booもうラーメンからはなれられない体質になつてたりして`
- `r10` (`ok`): `でもあんなまぐれはもう一生ない気もする･･･`
- `r11` (`ok`): `冷蔵庫とかテレビとか買ったら気ィ変になるんじゃなかろうか`
- `r12` (`ok`): `でもラーメンライスっておいしいんしたもん`
- `r13` (`ok`): `九州ラーメンのき`
- `r14` (`ok`): `犬形ぐんです←うまかっちゃんはうまかばい!!!`
- `r15` (`empty`): ``

**Summary:** P50 OCR latency = **5335 ms**, max = **8398 ms**, pure Python `httpx` + protobuf (0 Node runtime).
