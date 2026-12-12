# 4-Layer Prompt Playbook for Shopee Video (Google Flow • Omni 2 • 15s • 720p • 9:16)

Use this playbook during **Stage 3** of `shopee-flow-pipeline` to turn `product.json` + reference images into high-converting, natural Vietnam UGC videos that keep the exact product faithful and avoid duplicate suppression on Shopee.

---

## Layer 1: Product DNA & Vietnam Real-Life Setting Matrix

Before writing any prompt, classify the product and pick an authentic **Vietnamese everyday setting** (never generic Western studio stock footage):

| Ngành hàng (Category) | Bối cảnh VN thực tế (Authentic Setting) | Nhân vật / Góc quay chuẩn |
| :--- | :--- | :--- |
| **Thời trang / Phụ kiện mặc** | Phòng ngủ sáng tự nhiên có gương toàn thân, rèm trắng nhẹ, tủ gỗ, ban công hoặc quán cà phê phố VN | Bạn nữ/nam trẻ VN 20–26 tuổi, phong thái tự nhiên như quay review cho bạn bè |
| **Gia dụng / Tiện ích nhà cửa** | Căn bếp chung cư VN gọn gàng, bàn ăn gỗ, phòng khách sáng tự nhiên, kệ nhà tắm sạch sẽ | Góc nhìn POV tay thao tác thật hoặc người trẻ VN test trực tiếp công dụng |
| **Mỹ phẩm / Skincare / Làm đẹp** | Bàn trang điểm ánh nắng sớm, gương tròn, phòng tắm hiện đại sáng dịu | Cận cảnh chất kem/serum trên mu bàn tay + thoa lên da sáng tự nhiên |
| **Phụ kiện công nghệ / Desk setup** | Bàn làm việc laptop, đèn bàn ấm nhẹ, góc học tập sinh viên/văn phòng VN | POV tay cắm/bấm/test trực tiếp + cận chi tiết cổng kết nối, đèn LED, độ gọn |
| **Đồ ăn vặt / Thực phẩm** | Bàn gỗ gần cửa sổ nắng xiên, đĩa gốm nhỏ, ly nước đá | POV xé bao bì ASMR, bẻ đôi khoe nhân/độ giòn, cắn thử biểu cảm hài lòng |

**Buyer Review Mining Rule**:
- Always weave **1–2 real customer praise phrases** from `product.json -> customer_reviews` into the visual proof and spoken line/caption (e.g., if buyers praise *"vải mát không nhăn"*, show hands stretching/smoothing the fabric in daylight!).

---

## Layer 2: Anti-Duplicate Angle Matrix (1 Product → 5–8 Completely Different Videos)

Never repeat the same camera angle or opening across a batch. Assign a distinct angle to each video:

1. **Angle 1 — Authentic POV Unboxing (`unboxing-pov`)**: First-person handheld unboxing on a bright wooden desk; pulling the exact product out, rotating it slowly in daylight to prove real-life build quality.
2. **Angle 2 — Problem → Solution Demo (`problem-solution`)**: First 3s show the relatable everyday annoyance → immediately demonstrate the product solving it cleanly and effortlessly.
3. **Angle 3 — ASMR Macro Texture & Detail Proof (`macro-detail-asmr`)**: Extreme close-up of material, stitching, finish, hinge/cap click, fabric drape or texture with crisp natural sound (great with zero dialogue or brief whisper-soft comment).
4. **Angle 4 — Everyday Vietnam Lifestyle / Try-On (`lifestyle-demo`)**: Young Vietnamese creator naturally using or wearing the product in a realistic home/cafe/desk environment, turning gently to show real scale and fit.
5. **Angle 5 — Honest Friend-to-Friend UGC Review (`ugc-honest-review`)**: Natural smartphone selfie/medium shot holding the product near the face/chest with genuine surprise at quality-for-price, then showing a clean close-up hero angle.
6. **Angle 6 — Compact / Portability / Practical Test (`practical-test`)**: Putting the item into a bag, testing stability/fit/capacity/water-resistance in real motion.
7. **Angle 7 — Before / After Transformation (`before-after`)**: Cluttered/plain state in seconds 0–4 → tidy/upgraded result in seconds 5–15 featuring the product prominently.
8. **Angle 8 — Aesthetic Hero Deal Showcase (`hero-deal-showcase`)**: Warm sunlight slow handheld orbit highlighting colors and details, ending on a clean hero frame inviting viewers to tap the bottom-left cart.

---

## Layer 3: 15-Second Multi-Beat Timeline + Shopee Safe-Zone

Every 15-second prompt MUST explicitly structure **3 distinct time beats** so the video stays dynamic from start to finish:

- **`0–3s (Visual Hook)`**: Immediate motion or curiosity trigger on frame 1 (hands bringing the product toward the lens, crisp unboxing reveal, instant problem moment, or tactile macro interaction).
- **`3–10s (Core Demo & Proof)`**: Medium-to-close demonstration of the hero benefit, real material quality, and how it works in real hands.
- **`10–15s (Hero Payoff & Cart Pause)`**: Clean, well-lit hero framing of the product held steady or resting cleanly for 2–3 seconds so viewers clearly recognize what they are buying and tap the cart.

### Shopee Video Safe-Zone Rule (CRITICAL)
Shopee Video overlays cover:
- **Bottom 25%** (`Y: 75%–100%`): Caption, hashtags, username, and **Orange Cart Button (bottom-left)**.
- **Right 18%** (`X: 82%–100%`): Like, Comment, Share, and Avatar icons.

Therefore, ALWAYS include in every prompt:
> `Frame the product cleanly in the upper-center to middle-left safe zone of the vertical 9:16 frame, leaving the bottom 25% and right edge uncluttered.`

---

## Layer 4: Bilingual Omni 2 Technical Prompt Formula

Always write the **visual, camera, lighting, physics, and product-lock instructions in crisp English**, and put **spoken Vietnamese dialogue (when enabled) inside quotation marks** with explicit voice & accent direction.

### Mandatory Guardrails (Include in EVERY Prompt)
1. **Product Visual Lock**:
   `Keep the exact product design, shape, colors, proportions, materials, and original markings from the uploaded reference image 100% faithful; do not morph, restyle, or invent random logos.`
2. **Anti-AI-Text Lock**:
   `Strictly no on-screen text, no floating captions, no subtitles, no prices, no watermarks, and no UI overlays.`
3. **Authentic Smartphone UGC Feel**:
   `Vertical 9:16 smartphone UGC video, 15 seconds, crisp 720p, natural Vietnamese home daylight, realistic subtle handheld movement, authentic skin/fabric/surface textures, no artificial CGI gloss.`

### Audio Modes (Match User Preference or Mix Across Batch)
- **Mode A — Natural Vietnamese Dialogue (Best for Angles 2, 4, 5)**:
  - Keep spoken script to **28–38 Vietnamese words** (fits comfortably in 12–14 seconds at natural speaking pace without rushing!).
  - Example specification:
    `Audio: Clear, natural young Vietnamese female voice (warm conversational accent, friendly review tone, realistic room acoustics, soft subtle ambient sounds, no loud background music) speaking: "Lúc đầu thấy giá mềm tưởng bình thường thôi, ai ngờ cầm lên chắc tay với đẹp hơn ảnh nhiều luôn á! Dùng tiện cực kỳ, mọi người bấm giỏ hàng góc trái xem deal nha!"`
- **Mode B — Pure Natural Sound / ASMR (Best for Angles 1, 3, 6, 8)**:
  - Zero voice distortion risk, universally clean:
    `Audio: Crisp natural real-life foley and subtle ASMR sounds only — gentle packaging rustle, soft tactile touch, realistic ambient room tone, no speech and no artificial music.`

---

## Ready-to-Adapt Prompt Template (15s • Omni 2 • 720p • 9:16)

```text
Vertical 9:16 smartphone UGC review video, 15 seconds, crisp 720p. Keep the exact product design, shape, colors, proportions, materials, and markings from the reference image 100% faithful without morphing or inventing logos. Frame the product clearly in the center-upper safe zone of the 9:16 portrait frame, leaving the bottom 25% and right margin clean. Strictly no on-screen text, no subtitles, no watermarks, no UI graphics.

Setting & Subject: [Authentic Vietnamese setting + young Vietnamese hands/creator matching category]. Warm natural daylight, realistic textures, subtle handheld smartphone movement.

Timeline:
- 0s–3s (Hook): [Immediate visual hook action bringing the exact reference product into crisp focus].
- 3s–10s (Demo & Proof): [Clear hands-on demonstration of key selling point / material close-up / real-life usage proving quality].
- 10s–15s (Hero Payoff): [Smooth settle onto a bright, flattering hero view of the product, holding steady with natural appeal].

Audio: [Mode A Vietnamese spoken line (28–38 words) OR Mode B crisp real-life ASMR/foley].
```

---

## Shopee Caption & Hashtag Rules (Hard Limit: ≤ 150 Characters Total)

`len(caption + "\n\n" + " ".join(hashtags))` MUST be **≤ 150 characters** and **unique per video**!
- **Structure**: `[Hook ngắn 1 câu theo đúng góc quay] + [Lợi ích thực tế] + [CTA nhẹ]` (80–105 chars) + `3 hashtags` (~35–45 chars).
- **Examples** (all well under 150 chars):
  - Unboxing: `Khui hàng ngoài đời còn xịn hơn ảnh luôn, hoàn thiện cực nét! Bấm giỏ hàng săn deal hời nhé` + `#shopeevideo #unboxing #reviewthat` (128 chars)
  - Detail: `Cận cảnh chất liệu dày dặn sờ cực thích tay, tầm giá này quá đáng tiền luôn!` + `#shopeevideo #review #dealhot` (107 chars)
  - Demo: `Dùng thử mới thấy tiện thật sự, tiết kiệm bao nhiêu thời gian mỗi ngày. Giỏ hàng góc trái nha!` + `#shopeevideo #giadung #xuhuong` (127 chars)
