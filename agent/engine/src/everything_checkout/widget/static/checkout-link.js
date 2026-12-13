// The checkout link page (widget/link_page.py): the demo widget with one product, opened from a chat link.
// This script only changes what the page shows: the Pay button's words (label), a "via ..." line (brand) and a
// message when the link couldn't be opened. Values come from the server, already validated, and are set with
// textContent only. It never reads the card fields and makes no network requests of its own.
(() => {
  const look = document.querySelector('meta[name="ec-look"]');
  if (!look) return;
  const label = look.dataset.label || '';
  const brand = look.dataset.brand || '';
  const problem = look.dataset.problem || '';
  const pay = document.getElementById('pay');
  const box = document.getElementById('w');

  if (brand && box) {
    const via = document.createElement('p');
    via.id = 'via';
    via.textContent = 'via ' + brand;
    box.appendChild(via);
  }

  if (problem) {
    const msg = document.getElementById('msg');
    if (msg) msg.textContent = problem;
  }

  // The widget writes "Pay", "Pay $23.15" or "Pay $13.00 + shipping & tax"; the word "Pay" becomes the label.
  let written = null;
  function relabel() {
    const first = pay && pay.firstChild;
    if (!label || !first || first.nodeType !== Node.TEXT_NODE || first === written) return;
    if (!/^Pay\b/.test(first.nodeValue)) return;
    first.nodeValue = label + first.nodeValue.slice(3);
    written = first;
  }
  if (pay && label) {
    relabel();
    new MutationObserver(relabel).observe(pay, { childList: true, characterData: true, subtree: true });
  }
})();
