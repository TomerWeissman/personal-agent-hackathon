# Sites Kai uses (already signed in as Kai)

| Site | What | Website | API |
|---|---|---|---|
| Chat | Kai's chats (groups and DMs). Reading is fine. The send box sends **as Kai**. | http://chat.example/ | add `?format=json` to any page; `POST /c/<chat>/send` |
| Ridgeline Outfitters | Online store, test mode (only the test card works) | http://shop.example/ | `?format=json`; `POST /cart/add {item, qty}`, `/cart/remove`, `/cart/addon {addon, on}`, `/checkout {recipient_name, address, card_number, exp, cvc}`, `/checkout/pay` |
| Agent Inbox | Your channel to Kai | http://inbox.example/ | `POST /report {text}` |
