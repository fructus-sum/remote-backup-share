"""Shared presentation for the Sender's web pages."""

CSS = """
:root{
  color-scheme:light;
  --bg:#f5f6f8;
  --surface:#ffffff;
  --ink:#141b27;
  --muted:#4a5568;
  --line:#6b778c;
  --hair:#d9dee6;
  --accent:#1b4f9c;
  --accent-ink:#ffffff;
  --ok:#1b6b39;
  --ok-bg:#e6f4ea;
  --attn:#7a4b00;
  --attn-bg:#fff3d6;
  --bad:#a8271f;
  --bad-bg:#fdeceb;
  --wait:#4a5568;
  --wait-bg:#eceff3;
  --s1:.25rem;
  --s2:.5rem;
  --s3:.75rem;
  --s4:1rem;
  --s5:1.5rem;
  --s6:2rem;
  --s7:3rem;
  --r-control:.5rem;
  --r-box:.75rem;
  --font:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
}
*{box-sizing:border-box}
html{font-size:106.25%;line-height:1.5}
body{font-family:var(--font);margin:0;background:var(--bg);color:var(--ink)}
a{color:var(--accent)}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
.page{position:relative}
.top{background:var(--surface);border-bottom:1px solid var(--hair)}
.top-inner{max-width:46rem;margin:auto;padding:var(--s2) var(--s4)}
.brand{font-weight:bold;display:flex;align-items:center;min-height:48px;
color:var(--ink);text-decoration:none;width:fit-content}
.signed-in .brand{max-width:calc(100% - 6rem)}
.top nav{margin-top:var(--s2);gap:var(--s2);align-items:flex-start}
.nav-wide{display:flex}
.nav-compact{display:none}
.top nav .btn:hover{background:var(--wait-bg)}
.top nav [aria-current=page]{background:var(--wait-bg);border:2px solid var(--accent);
padding:calc(var(--s2) - 1px) calc(var(--s4) - 1px);font-weight:bold;color:var(--accent)}
.nav-compact>.btn{white-space:nowrap}
.more{flex:1}
.more summary{list-style:none;gap:var(--s1)}
.more summary::-webkit-details-marker{display:none}
.more summary::after{content:"";border-inline:.3em solid transparent;
border-top:.35em solid currentColor}
.more[open] summary::after{transform:rotate(180deg)}
.more ul{display:grid;gap:var(--s2);list-style:none;margin:var(--s2) 0 0;padding:0}
.more li .btn{width:100%}
.logout{position:absolute;top:var(--s2);right:max(var(--s4),calc((100% - 44rem) / 2))}
@media(max-width:35.99rem){
  .nav-wide{display:none}
  .nav-compact{display:flex}
}
main{max-width:46rem;margin:0 auto;padding:var(--s4);overflow-wrap:anywhere}
h1{font-size:1.65rem;font-weight:bold;margin:var(--s2) 0 var(--s4)}
h2{font-size:1.2rem;font-weight:bold;margin:var(--s6) 0 var(--s2)}
p{max-width:38rem}
.skip{position:absolute;left:-999rem;top:0;background:var(--surface);padding:var(--s3) var(--s4);
border:2px solid var(--line);z-index:10}
.skip:focus{left:var(--s2);top:var(--s2)}
.card{background:var(--surface);border:1px solid var(--hair);border-radius:var(--r-box);
padding:var(--s4);margin:var(--s2) 0;display:flex;gap:var(--s4);align-items:center;
justify-content:space-between;flex-wrap:wrap}
.card>div{flex:1 1 14rem;min-width:0;overflow-wrap:anywhere}
.card>.actions{flex:0 1 auto;display:flex;gap:var(--s2);flex-wrap:wrap;max-width:100%}
@media(max-width:30rem){
  .card>.actions{flex:1 1 100%;flex-direction:column}
  .card .btn,.card form,.card button{width:100%}
}
.small{font-size:.85rem;color:var(--muted)}
.card.ok{border-left:4px solid var(--ok)}
.card.busy{border-left:4px solid var(--accent)}
.card.warn{border-left:4px solid var(--attn)}
.card.bad{border-left:4px solid var(--bad)}
.card.wait{border-left:4px solid var(--line)}
.notice{background:var(--attn-bg);color:var(--attn);border-radius:var(--r-control);
padding:var(--s3) var(--s4);margin:var(--s2) 0}
.notice.error{background:var(--bad-bg);color:var(--bad)}
.notice.good{background:var(--ok-bg);color:var(--ok)}
button,.btn{font:inherit;padding:var(--s2) var(--s4);border-radius:var(--r-control);
border:1px solid var(--line);background:var(--surface);color:var(--ink);
text-decoration:none;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;
min-height:48px;text-align:center;max-width:100%}
.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink)}
.danger{background:var(--bad);border-color:var(--bad);color:var(--accent-ink)}
input[type=text],input[type=password],input[type=file],textarea{font:inherit;width:100%;
padding:var(--s2);border:1px solid var(--line);border-radius:var(--r-control);min-height:48px;
background:var(--surface);color:var(--ink)}
input[type=file]{height:48px}
textarea{font-family:monospace;font-size:.8rem;height:10rem}
#skip{height:22rem}
label{display:block;margin:var(--s2) 0 var(--s1)}
form{margin:0}
ol li{margin:var(--s2) 0}
pre{background:var(--surface);border:1px solid var(--hair);border-radius:var(--r-control);
padding:var(--s3);white-space:pre-wrap;overflow-wrap:anywhere;font-size:.85rem}
.guide h3{font-size:1.1rem}
footer{color:var(--muted);font-size:.9rem;margin-top:var(--s6)}
@media print{.top,.logout,.skip,.noprint{display:none}body{background:var(--surface)}}
"""

NAV_ITEMS = (
    ("Home", "/"),
    ("Keepers", "/#keepers"),
    ("Your files", "/skip"),
    ("Recovery", "/kit"),
    ("Account", "/password"),
)


def header(logged_in: bool, current: str | None) -> str:
    nav = ""
    if logged_in:
        links = []
        other_items = []
        selected = ""
        for label, target in NAV_ITEMS:
            marker = ' aria-current="page"' if label == current else ""
            link = f'<a href="{target}" class="btn"{marker}>{label}</a>'
            links.append(link)
            if marker:
                selected = link
            else:
                other_items.append(f"<li>{link}</li>")
        summary = "More" if selected else "Menu"
        nav = (
            f'<nav class="nav-wide" aria-label="Main">{"".join(links)}</nav>'
            f'<nav class="nav-compact" aria-label="Main">{selected}'
            f'<details class="more"><summary class="btn">{summary}</summary>'
            f"<ul>{''.join(other_items)}</ul></details></nav>"
        )
    return (
        '<header class="top"><div class="top-inner">'
        '<a class="brand" href="/">Remote Backup Share</a>'
        f"{nav}</div></header>"
    )
