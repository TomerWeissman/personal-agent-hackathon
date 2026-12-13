// Canned run for /?demo=1, shaped like nf/run.py events. Loops.
window.Demo = (function () {
  const ev = (dt, kind, data) => ({ dt, kind, ...data });
  const SEQ = [
    ev(0, "run", { status: "start", friend: "Megan", source: "group" }),
    ev(0.4, "step", { n: 1, title: "Trigger", friend: "Megan", text: "Happy birthday Megan!!", days_late: 0, source: "group" }),
    ev(1.6, "guard", { rule: "budget", target: 40, cap: 75, days_late: 0, msg: "Budget $40 (0 days late), hard cap $75" }),
    ev(2.8, "step", { n: 2, title: "Reading the chat", friend: "Megan" }),
    ev(3.6, "log", { msg: "Read 1,284 messages with Megan (last 12 months, read only)" }),
    ev(4.8, "evidence", { quote: "my french press cracked again, I'm drinking instant like an animal", date: "2026-10-02", sender: "Megan", signal: "need" }),
    ev(5.6, "evidence", { quote: "I've been getting really into film photography lately", date: "2026-08-19", sender: "Megan", signal: "interest" }),
    ev(6.4, "evidence", { quote: "every time I see a nice ceramic mug I want it", date: "2026-06-11", sender: "Megan", signal: "like" }),
    ev(7.6, "step", { n: 3, title: "Gift ideas" }),
    ev(8.4, "log", { msg: "Ideas: glass french press ≤ $40 · 35mm film 3-pack ≤ $40 · handmade ceramic mug ≤ $40" }),
    ev(9.4, "step", { n: 4, title: "Searching stores" }),
    ev(10.0, "browser", { session_id: "s1", viewer_url: "demo:press", label: "Search · french press" }),
    ev(10.6, "browser", { session_id: "s2", viewer_url: "demo:film", label: "Search · 35mm film" }),
    ev(11.2, "browser", { session_id: "s3", viewer_url: "demo:mug", label: "Search · ceramic mug" }),
    ev(14.0, "guard", { rule: "option_price", price: 89, allowed: false, msg: "Fellow Clara press $89 is over the $75 hard cap: dropped" }),
    ev(15.4, "option", { title: "Bodum Chambord French Press 8-cup", price: 34.99, currency: "USD", store: "Uncommon Goods", url: "#", image: "",
      evidence: { quote: "my french press cracked again, I'm drinking instant like an animal", date: "2026-10-02", sender: "Megan" } }),
    ev(16.0, "option", { title: "Kodak Portra 400, 35mm, 3 rolls", price: 38.5, currency: "USD", store: "B&H Photo", url: "#", image: "",
      evidence: { quote: "I've been getting really into film photography lately", date: "2026-08-19", sender: "Megan" } }),
    ev(16.6, "option", { title: "Speckled stoneware mug, handmade", price: 28, currency: "USD", store: "Etsy", url: "#", image: "",
      evidence: { quote: "every time I see a nice ceramic mug I want it", date: "2026-06-11", sender: "Megan" } }),
    ev(17.2, "browser", { session_id: "s2", status: "closed" }),
    ev(17.4, "browser", { session_id: "s3", status: "closed" }),
    ev(17.8, "step", { n: 5, title: "Waiting for Tomer's pick" }),
    ev(20.5, "log", { msg: "Tomer picks option 1: Bodum Chambord French Press 8-cup" }),
    ev(21.2, "step", { n: 6, title: "Checkout (test card, never presses Pay)", store: "Uncommon Goods" }),
    ev(21.8, "browser", { session_id: "c1", viewer_url: "demo:checkout", label: "Checkout · Uncommon Goods" }),
    ev(24.0, "log", { msg: "Dry run to the payment step: subtotal $34.99, shipping $9.99, tax $3.06" }),
    ev(25.0, "guard", { rule: "total_vs_cap", price: 48.04, allowed: false, msg: "Total $48.04 is over the $40 target: trying cheaper shipping" }),
    ev(27.0, "log", { msg: "Switched to economy shipping ($0.00 over $35 spend)" }),
    ev(28.0, "guard", { rule: "total_vs_cap", price: 38.05, allowed: true, msg: "Total $38.05 within the $40 target and under the $75 cap: card may be entered" }),
    ev(29.4, "log", { msg: "Filled test card 4242 4242 4242 4242; stopped before the Pay button" }),
    ev(30.4, "step", { n: 7, title: "Receipt" }),
    ev(31.0, "receipt", { status: "paid_test_mode", total: 38.05, shipping: 0, tax: 3.06,
      option: { title: "Bodum Chambord French Press 8-cup", price: 34.99, currency: "USD", store: "Uncommon Goods",
        evidence: { quote: "my french press cracked again, I'm drinking instant like an animal", date: "2026-10-02", sender: "Megan" } } }),
  ];
  const FAKE = {
    press: { url: "uncommongoods.com/search?q=french+press", emoji: "☕", h: "Bodum Chambord French Press", p: "$34.99" },
    film: { url: "bhphotovideo.com/c/search?q=portra+400", emoji: "🎞️", h: "Kodak Portra 400 · 3 pack", p: "$38.50" },
    mug: { url: "etsy.com/search?q=handmade+ceramic+mug", emoji: "🍵", h: "Speckled Stoneware Mug", p: "$28.00" },
  };
  function fakeViewer(key) {
    if (key === "checkout") {
      return `<div class="fake"><div class="bar">🔒 <span class="url">uncommongoods.com/checkout/payment</span></div>
        <div class="pg"><div class="info"><h3>Payment</h3><div class="ln" style="width:60%"></div>
        <div class="cardform">Card number<div>4242 4242 4242 4242</div>Expiry / CVC<div>12/34 · 123</div></div>
        <div class="paybtn">Place order · $38.05</div></div>
        <div class="info"><h3>Order summary</h3><div>French Press 8-cup — $34.99</div><div>Shipping — $0.00</div><div>Tax — $3.06</div><div class="pr" style="margin-top:8px">$38.05</div></div></div></div>`;
    }
    const f = FAKE[key] || FAKE.press;
    return `<div class="fake"><div class="bar">🔒 <span class="url">${f.url}</span></div>
      <div class="pg"><div class="img">${f.emoji}</div><div class="info"><div class="ln" style="width:40%"></div><h3>${f.h}</h3>
      <div class="pr">${f.p}</div><div class="ln"></div><div class="ln" style="width:80%"></div><div class="ln" style="width:65%"></div>
      <div style="margin-top:12px"><span class="btn">Add to cart</span></div></div></div></div>`;
  }
  function play(handle) {
    const t0 = Date.now() / 1000;
    let loop = 0;
    const once = () => {
      const base = Date.now() / 1000;
      SEQ.forEach((e, i) => setTimeout(() => { const { dt, ...rest } = e; handle({ id: loop * 1000 + i, t: base + dt, ...rest }); }, e.dt * 1000));
      loop++;
      setTimeout(once, (SEQ[SEQ.length - 1].dt + 12) * 1000);
    };
    once();
  }
  return { play, fakeViewer, SEQ };
})();
