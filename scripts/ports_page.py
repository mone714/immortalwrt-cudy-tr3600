"""Teach the port page of the network wizard to keep a USB card next to the wired WAN.

The page ships minified without its source, so this replaces exact pieces of it.
luci/tr3600_ports.lua is the other half and marks the USB cards.
"""
import hashlib
import re
import sys
from pathlib import Path

FOLDER = 'luci/luci-app-quickstart/htdocs/luci-static/quickstart'

LOADED = ('l.interfaces[$].firewallType=="wan"?c.wan.push(l.interfaces[$]):'
          'l.interfaces[$].firewallType=="lan"&&c.lan.push(l.interfaces[$])}}});')
# On the WAN, checking a wired port replaces the wired one only, a USB card the USB
# one only. Without a "wan" the USB card has a row of its own. It can be unchecked.
CHECKED = 'c.wan[k].deviceNames=[w]}'
SAVED = 'we.Network.POSTInterfaceConfig.POST({configs:f})'

# While the page is open, cards that come and go do so on the page as well, with
# the check mark the router gave them. Other changes not saved yet are kept. The
# page's own request function would announce an expired login every time.
FOLLOW = '''
const tr3600Ports={usb:n=>l.devices.some(d=>d.usb&&d.name==n),rows:{},
place(result){
const rows={};
for(const d of result.devices||[])if(d.usb){const row=(result.interfaces||[]).find(r=>(r.deviceNames||[]).includes(d.name));rows[d.name]=row?row.name:""}
return rows},
take(name){for(const row of[...c.wan,...c.lan])row.deviceNames&&(row.deviceNames=row.deviceNames.filter(n=>n!=name))},
follow(result){
const rows=this.place(result);
for(const name in this.rows)if(!(name in rows)){this.take(name);l.devices=l.devices.filter(d=>d.name!=name)}
for(const name in rows){
this.usb(name)||l.devices.push(result.devices.find(d=>d.name==name));
if(rows[name]===this.rows[name])continue;
this.take(name);
const row=rows[name]&&[...c.wan,...c.lan].find(r=>r.name==rows[name]);
row&&(row.deviceNames=[...row.deviceNames||[],name])}
this.rows=rows},
check(row,name){
const old=row.deviceNames||[],both=row.name=="wan"?old:[];
row.deviceNames=!this.usb(name)?[name,...both.filter(n=>this.usb(n))]:
/^(usb)?wan$/.test(row.name)&&old.includes(name)?old.filter(n=>n!=name):[...both.filter(n=>!this.usb(n)),name]}};
const tr3600Timer=setInterval(()=>{
if(!document.querySelector("#page .add-row"))return clearInterval(tr3600Timer);
document.hidden||u.value||fetch("/cgi-bin/luci/istore/network/interface/config/").then(f=>f.json()).then(f=>{f.result&&!u.value&&tr3600Ports.follow(f.result)}).catch(()=>{})},5000);
'''.replace('\n', '')

REPLACEMENTS = [
    (LOADED, LOADED.replace('}}});', '}tr3600Ports.rows=tr3600Ports.place(k)}});') + FOLLOW),
    (CHECKED, 'tr3600Ports.check(c.wan[k],w)}'),
    (SAVED, SAVED.replace('configs:f', 'configs:f,seen:l.devices.map(d=>d.name)')),
]


# Browsers keep a script for as long as its address stays the same, and two
# addresses of one script would run it twice. So mark the version wherever one of
# the scripts that import each other is named, as often as given here.
IMPORT = r'("\./(?:app|FastnetInstallDialog|installClient)\.js\?v=[\w-]+)(")'
VERSIONS = [
    (f'{FOLDER}/app.js', IMPORT, 3), (f'{FOLDER}/index.js', IMPORT, 1),
    (f'{FOLDER}/FastnetInstallDialog.js', IMPORT, 1), (f'{FOLDER}/installClient.js', IMPORT, 1),
    ('luci/luci-app-quickstart/luasrc/view/quickstart/main.htm', r'(\basset_version = "[^"]+)(")', 1),
]


def edit(path, pattern, new, expected):
    text, count = re.subn(pattern, new, path.read_text(encoding='utf-8'))
    if count != expected:
        raise SystemExit(f'The port page has changed, {path.name} has {count} instead of {expected}: {pattern[:90]}')
    path.write_text(text, encoding='utf-8')


def patch(feed):
    feed = Path(feed)
    page = feed / FOLDER / 'app.js'
    for old, new in REPLACEMENTS:
        edit(page, re.escape(old), lambda _: new, 1)
    stamp = hashlib.sha256(page.read_bytes()).hexdigest()[:8]
    for name, pattern, count in VERSIONS:
        edit(feed / name, pattern, rf'\g<1>-{stamp}\2', count)


if __name__ == '__main__':
    patch(sys.argv[1])
