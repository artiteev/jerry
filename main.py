import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qsl

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    Update,
    WebAppInfo,
)
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field


# -----------------------------------------------------------------------------
# Jerry Shop — Telegram bot + Telegram Mini App in one Python file.
# Product data and orders are stored in Render PostgreSQL, never in local files.
# -----------------------------------------------------------------------------

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("jerry-shop")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
STORE_NAME = os.getenv("STORE_NAME", "Jerry").strip() or "Jerry"
WEBHOOK_SECRET_RAW = os.getenv("WEBHOOK_SECRET", "jerry-default-webhook-secret")
WEBHOOK_SECRET = (
    WEBHOOK_SECRET_RAW.replace("+", "-").replace("/", "_").replace("=", "")[:256]
)
APP_URL = (
    os.getenv("APP_URL", "").strip()
    or os.getenv("RENDER_EXTERNAL_URL", "").strip()
    or ("https://" + os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
        if os.getenv("RENDER_EXTERNAL_HOSTNAME") else "")
).rstrip("/")

try:
    ADMIN_ID = int(ADMIN_ID_RAW)
except (TypeError, ValueError):
    ADMIN_ID = 0

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

bot: Bot | None = None
dp = Dispatcher()
router = Router()
dp.include_router(router)
pool: asyncpg.Pool | None = None


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id BIGSERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Sichqonchalar',
    price BIGINT NOT NULL CHECK (price >= 0),
    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    image_url TEXT NOT NULL DEFAULT '',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS products_active_idx ON products (is_active, id DESC);

CREATE TABLE IF NOT EXISTS orders (
    id BIGSERIAL PRIMARY KEY,
    tg_user_id BIGINT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    customer_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    address TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT '',
    payment_method TEXT NOT NULL,
    items JSONB NOT NULL,
    total BIGINT NOT NULL CHECK (total >= 0),
    status TEXT NOT NULL DEFAULT 'Yangi',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS orders_user_idx ON orders (tg_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS orders_status_idx ON orders (status, created_at DESC);
"""


# ------------------------------- Mini App HTML -------------------------------

MINI_APP_HTML = r'''<!doctype html>
<html lang="uz">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="theme-color" content="#10131d">
  <title>Jerry — Kompyuter sichqonchalari</title>
  <script src="https://telegram.org/js/telegram-web-app.js?65"></script>
  <style>
    :root{color-scheme:dark;--bg:#10131d;--panel:#191e2b;--panel2:#202738;--text:#f7f8fc;--muted:#9ba6bb;--line:#2c3548;--accent:#9cf56b;--accent2:#70db91;--danger:#ff7272;--radius:21px}
    *{box-sizing:border-box}body{margin:0;background:radial-gradient(900px 380px at 50% -180px,#354b4a 0%,transparent 70%),var(--bg);color:var(--text);font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;padding-bottom:calc(100px + env(safe-area-inset-bottom))}
    button,input,textarea,select{font:inherit}button{cursor:pointer} .wrap{max-width:760px;margin:auto;padding:18px 16px 26px}
    .top{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:5px 0 22px}.brand{display:flex;align-items:center;gap:11px}.logo{height:45px;width:45px;border-radius:15px;background:linear-gradient(145deg,#b5ff85,#58d992);display:grid;place-items:center;color:#10171a;font-weight:1000;font-size:21px;box-shadow:0 8px 26px #8beb7133}.brand b{font-size:18px;letter-spacing:.5px}.brand small{display:block;color:var(--muted);font-size:11px;margin-top:2px}.avatar{border:1px solid var(--line);border-radius:50%;width:39px;height:39px;display:grid;place-items:center;color:var(--accent);font-weight:800;background:var(--panel)}
    .hero{background:linear-gradient(125deg,#253d38,#202b36 72%);border:1px solid #3a5149;border-radius:26px;padding:21px 20px;position:relative;overflow:hidden;margin-bottom:21px}.hero:after{content:"🖱️";position:absolute;right:16px;bottom:-9px;font-size:92px;opacity:.18;transform:rotate(-16deg)}.eyebrow{color:var(--accent);font-size:11px;font-weight:800;letter-spacing:1.4px;text-transform:uppercase}.hero h1{font-size:26px;line-height:1.12;margin:10px 0 8px;max-width:75%}.hero p{color:#c2d0ca;font-size:13px;line-height:1.5;max-width:72%;margin:0}.hero .tag{display:inline-flex;margin-top:14px;background:#a4f77a1c;color:#d9ffc7;padding:7px 10px;border-radius:99px;font-size:11px;font-weight:700}
    .section-head{display:flex;align-items:end;justify-content:space-between;margin:24px 2px 13px}.section-head h2{font-size:18px;margin:0}.muted{color:var(--muted)}.tiny{font-size:11px}
    .search{width:100%;border:1px solid var(--line);border-radius:15px;background:var(--panel);color:var(--text);padding:14px 15px;outline:none}.search:focus,.field:focus{border-color:#8ce96b;box-shadow:0 0 0 3px #9cf56b19}
    .chips{display:flex;gap:8px;overflow:auto;padding:13px 0 4px;scrollbar-width:none}.chip{white-space:nowrap;border:1px solid var(--line);background:var(--panel);color:#bac3d2;padding:9px 13px;border-radius:99px;font-size:12px}.chip.active{background:var(--accent);color:#152018;border-color:var(--accent);font-weight:800}
    .grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.product{background:var(--panel);border:1px solid var(--line);border-radius:19px;overflow:hidden;min-width:0}.pimg{height:142px;background:linear-gradient(145deg,#273244,#1c2633);display:grid;place-items:center;overflow:hidden;position:relative}.pimg img{height:100%;width:100%;object-fit:cover}.pimg .emoji{position:absolute;pointer-events:none;font-size:58px;opacity:.85}.stock{position:absolute;left:9px;top:9px;background:#10151dcc;color:#cfe5d2;border:1px solid #ffffff1a;border-radius:99px;padding:5px 8px;font-size:10px}.pbody{padding:12px}.cat{color:var(--accent);font-size:10px;font-weight:800;text-transform:uppercase;letter-spacing:.5px}.pbody h3{font-size:14px;margin:6px 0;line-height:1.3;min-height:36px}.desc{color:var(--muted);font-size:11px;line-height:1.45;min-height:31px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}.buyrow{display:flex;align-items:center;justify-content:space-between;gap:5px;margin-top:12px}.price{font-weight:900;font-size:14px}.add{border:0;background:var(--accent);color:#152018;border-radius:12px;padding:9px 11px;font-weight:900;font-size:12px}.add:disabled{opacity:.4;cursor:not-allowed}
    .empty{padding:30px 18px;text-align:center;border:1px dashed #3b465c;border-radius:18px;color:var(--muted);font-size:13px;line-height:1.6}.empty .big{font-size:38px;margin-bottom:10px}
    .bottom{position:fixed;bottom:0;left:0;right:0;z-index:20;padding:10px 14px calc(10px + env(safe-area-inset-bottom));background:#10131deF;backdrop-filter:blur(18px);border-top:1px solid #30394a}.nav{max-width:720px;margin:auto;display:grid;grid-template-columns:repeat(4,1fr);gap:7px}.nav button{border:0;background:transparent;color:#8995aa;padding:8px 3px;border-radius:13px;font-size:10px;display:grid;gap:4px;justify-items:center}.nav button .ico{font-size:19px}.nav button.active{color:var(--accent);background:#a1f36b12}.nav button:disabled{display:none}.cart-float{position:fixed;bottom:82px;left:16px;right:16px;z-index:18;max-width:700px;margin:auto;border:0;border-radius:16px;background:var(--accent);color:#142019;font-weight:900;padding:15px;box-shadow:0 9px 30px #0006;display:none;align-items:center;justify-content:space-between}
    .panel{background:var(--panel);border:1px solid var(--line);padding:15px;border-radius:18px;margin:12px 0}.field{display:block;width:100%;margin:7px 0 12px;padding:12px 13px;border-radius:12px;border:1px solid var(--line);background:#111724;color:var(--text);outline:none}.label{font-size:11px;color:#b5bfd0;font-weight:700}.primary{width:100%;border:0;border-radius:13px;padding:13px;background:var(--accent);color:#142019;font-weight:900}.secondary{border:1px solid var(--line);background:var(--panel2);color:var(--text);padding:10px 12px;border-radius:11px;font-weight:700}.danger{border:1px solid #623b45;background:#3c2029;color:#ffaaaa;padding:9px 11px;border-radius:10px}.row{display:flex;gap:10px;align-items:center}.between{justify-content:space-between}.hidden{display:none!important}.order{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:14px;margin:10px 0}.status{font-size:10px;padding:5px 8px;border-radius:99px;background:#34432f;color:#d7ffbd}.order h3{font-size:14px;margin:0 0 7px}.order p{font-size:11px;color:var(--muted);margin:5px 0;line-height:1.5}.admin-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.stat{background:var(--panel);border:1px solid var(--line);padding:13px 10px;border-radius:15px}.stat b{display:block;font-size:19px}.stat span{font-size:10px;color:var(--muted)}
    .modal{position:fixed;inset:0;z-index:40;background:#05070bd9;display:flex;align-items:flex-end;justify-content:center;padding:12px}.sheet{width:100%;max-width:720px;max-height:88vh;overflow:auto;background:#171d29;border:1px solid #344056;border-radius:24px 24px 15px 15px;padding:19px 16px 22px;box-shadow:0 20px 80px #0009}.sheet h2{font-size:18px;margin:0 0 15px}.x{border:0;background:#293346;color:white;border-radius:50%;height:32px;width:32px;font-size:19px}.toast{position:fixed;z-index:60;top:15px;left:16px;right:16px;max-width:650px;margin:auto;background:#d9ffc8;color:#152018;padding:13px 16px;border-radius:14px;font-size:13px;font-weight:800;box-shadow:0 8px 30px #0008;display:none}.notice{border:1px solid #66562c;background:#312a1c;color:#f4dca5;padding:11px;border-radius:12px;font-size:11px;line-height:1.5;margin-bottom:12px}
    @media(min-width:600px){.grid{grid-template-columns:repeat(3,minmax(0,1fr))}.pimg{height:165px}.hero h1{font-size:31px}}
  </style>
</head>
<body>
<div class="wrap">
  <header class="top"><div class="brand"><div class="logo">J</div><div><b>JERRY</b><small>Kompyuter sichqonchalari</small></div></div><div class="avatar" id="avatar">J</div></header>
  <div class="hero"><div class="eyebrow">Aniqlik. Tezlik. Nazorat.</div><h1>O‘zingizga mos sichqonchani tanlang.</h1><p>Ish, o‘qish va gaming uchun qulay kompyuter sichqonchalari.</p><span class="tag">⚡ Jerry online do‘koni</span></div>
  <div id="telegramNotice" class="notice hidden">Do‘konni to‘liq ishlatish uchun Telegram ichidagi Mini App orqali oching. Buyurtma berish Telegram profilingiz orqali tasdiqlanadi.</div>

  <section id="shopView">
    <input id="search" class="search" placeholder="🔎  Sichqoncha qidirish..." autocomplete="off">
    <div id="chips" class="chips"></div>
    <div class="section-head"><h2>Mahsulotlar</h2><span class="tiny muted" id="count"></span></div>
    <div id="products" class="grid"></div>
  </section>

  <section id="ordersView" class="hidden"><div class="section-head"><h2>Mening buyurtmalarim</h2><span class="tiny muted">Tarix</span></div><div id="myOrders"></div></section>

  <section id="adminView" class="hidden">
    <div class="section-head"><h2>Admin boshqaruvi</h2><span class="tiny" style="color:var(--accent)">Jerry Control</span></div>
    <div id="stats" class="admin-grid"></div>
    <div class="row between" style="margin:20px 0 10px"><b>Mahsulotlar</b><button class="secondary" onclick="openProductForm()">＋ Qo‘shish</button></div>
    <div id="adminProducts"></div>
    <div class="section-head"><h2>Buyurtmalar</h2><span class="tiny muted">Barcha mijozlar</span></div>
    <div id="adminOrders"></div>
  </section>
</div>

<button id="cartFloat" class="cart-float" onclick="openCart()"><span>🛒 Savatcha · <span id="cartCount">0</span> ta</span><span id="cartTotal">0 so‘m</span></button>
<div class="bottom"><nav class="nav">
  <button id="navShop" class="active" onclick="showView('shop')"><span class="ico">⌂</span>Do‘kon</button>
  <button id="navOrders" onclick="showView('orders')"><span class="ico">▤</span>Buyurtmalar</button>
  <button onclick="openCart()"><span class="ico">🛒</span>Savatcha</button>
  <button id="navAdmin" class="hidden" onclick="showView('admin')"><span class="ico">⚙</span>Admin</button>
</nav></div>
<div id="modal" class="modal hidden" onclick="if(event.target===this)closeModal()"><div class="sheet" id="sheet"></div></div>
<div class="toast" id="toast"></div>

<script>
const tg = window.Telegram?.WebApp;
const initData = tg?.initData || '';
const user = tg?.initDataUnsafe?.user || null;
if(tg){tg.ready();tg.expand();try{tg.setHeaderColor('#10131d');tg.setBackgroundColor('#10131d');}catch(e){}}
const $ = id => document.getElementById(id);
const money = n => new Intl.NumberFormat('uz-UZ').format(Number(n||0))+' so‘m';
const esc = s => String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let products=[],adminProductRows=[],categories=[],activeCategory='Barchasi',cart={},isAdmin=false,profile=null;
let currentView='shop';

function toast(msg){$('toast').textContent=msg;$('toast').style.display='block';clearTimeout(window.toastTimer);window.toastTimer=setTimeout(()=>$('toast').style.display='none',2800);}
function headers(){return {'Content-Type':'application/json','X-Telegram-Init-Data':initData};}
async function api(path,options={}){const res=await fetch(path,{...options,headers:{...headers(),...(options.headers||{})}});let data={};try{data=await res.json();}catch(e){}if(!res.ok)throw new Error(data.detail||data.error||'So‘rov bajarilmadi');return data;}
function showView(v){currentView=v;['shop','orders','admin'].forEach(x=>$(x+'View').classList.toggle('hidden',x!==v));['navShop','navOrders','navAdmin'].forEach(x=>$(x).classList.remove('active'));if(v==='shop')$('navShop').classList.add('active');if(v==='orders')$('navOrders').classList.add('active');if(v==='admin')$('navAdmin').classList.add('active');if(v==='orders')loadMyOrders();if(v==='admin'&&isAdmin)loadAdmin();if(tg)tg.MainButton.hide();}
async function init(){
  if(user){$('avatar').textContent=(user.first_name||'J').slice(0,1).toUpperCase();}
  if(!initData){$('telegramNotice').classList.remove('hidden');}
  try{if(initData){profile=await api('/api/session',{method:'POST',body:JSON.stringify({})});isAdmin=!!profile.is_admin;if(isAdmin)$('navAdmin').classList.remove('hidden');}}
  catch(e){toast(e.message);}
  $('search').addEventListener('input',renderProducts);
  await loadCatalog();
}
async function loadCatalog(){try{products=await api('/api/catalog');categories=['Barchasi',...new Set(products.map(p=>p.category).filter(Boolean))];renderChips();renderProducts();}catch(e){$('products').innerHTML='<div class="empty">Mahsulotlarni yuklashda xatolik yuz berdi.<br>'+esc(e.message)+'</div>';}}
function renderChips(){$('chips').innerHTML=categories.map(c=>`<button class="chip ${c===activeCategory?'active':''}" data-category="${esc(c)}">${esc(c)}</button>`).join('');$('chips').querySelectorAll('[data-category]').forEach(btn=>btn.addEventListener('click',()=>{activeCategory=btn.dataset.category;renderChips();renderProducts();}));}
function renderProducts(){const q=$('search').value.toLowerCase().trim();const list=products.filter(p=>(activeCategory==='Barchasi'||p.category===activeCategory)&&(!q||(p.title+' '+p.description+' '+p.category).toLowerCase().includes(q)));$('count').textContent=list.length+' ta';if(!list.length){$('products').innerHTML='<div class="empty" style="grid-column:1/-1"><div class="big">🖱️</div>Hozircha bu bo‘limda mahsulot yo‘q.<br>Yangi mahsulotlar tez orada qo‘shiladi.</div>';return;}
  $('products').innerHTML=list.map(p=>`<article class="product"><div class="pimg">${p.image_url?`<img loading="lazy" src="${esc(p.image_url)}" onerror="this.remove()">`:''}<span class="emoji">🖱️</span><span class="stock">${p.stock>0?'Mavjud: '+p.stock+' ta':'Tugagan'}</span></div><div class="pbody"><div class="cat">${esc(p.category)}</div><h3>${esc(p.title)}</h3><div class="desc">${esc(p.description||'Jerry do‘konidan sifatli mahsulot.')}</div><div class="buyrow"><span class="price">${money(p.price)}</span><button class="add" ${p.stock<1?'disabled':''} onclick="addToCart(${p.id})">＋ Savatga</button></div></div></article>`).join('');}
function addToCart(id){const p=products.find(x=>x.id===id);if(!p||p.stock<1)return;const qty=cart[id]?.qty||0;if(qty>=p.stock){toast('Omborda bundan ortiq mahsulot yo‘q');return;}cart[id]={product:p,qty:qty+1};updateCart();toast('Savatchaga qo‘shildi');}
function updateCart(){const entries=Object.values(cart),qty=entries.reduce((a,x)=>a+x.qty,0),total=entries.reduce((a,x)=>a+x.qty*x.product.price,0);$('cartCount').textContent=qty;$('cartTotal').textContent=money(total);$('cartFloat').style.display=qty?'flex':'none';}
function changeQty(id,delta){if(!cart[id])return;const next=cart[id].qty+delta;if(next<=0)delete cart[id];else if(next<=cart[id].product.stock)cart[id].qty=next;else toast('Omborda yetarli mahsulot yo‘q');updateCart();openCart();}
function closeModal(){$('modal').classList.add('hidden');}
function openModal(content){$('sheet').innerHTML=content;$('modal').classList.remove('hidden');}
function openCart(){const entries=Object.values(cart);if(!entries.length){openModal('<div class="row between"><h2>Savatcha</h2><button class="x" onclick="closeModal()">×</button></div><div class="empty"><div class="big">🛒</div>Savatchangiz hozircha bo‘sh.</div>');return;}const total=entries.reduce((a,x)=>a+x.qty*x.product.price,0);openModal(`<div class="row between"><h2>Savatcha</h2><button class="x" onclick="closeModal()">×</button></div>${entries.map(x=>`<div class="row between panel"><div style="min-width:0"><b>${esc(x.product.title)}</b><div class="tiny muted">${money(x.product.price)} × ${x.qty}</div></div><div class="row"><button class="secondary" onclick="changeQty(${x.product.id},-1)">−</button><b>${x.qty}</b><button class="secondary" onclick="changeQty(${x.product.id},1)">＋</button></div></div>`).join('')}<div class="row between" style="margin:18px 2px"><b>Jami</b><b style="font-size:20px">${money(total)}</b></div><button class="primary" onclick="openCheckout()">Buyurtmani rasmiylashtirish →</button>`);}
function openCheckout(){const entries=Object.values(cart);if(!entries.length)return;const n=user?[user.first_name,user.last_name].filter(Boolean).join(' '):'';openModal(`<div class="row between"><h2>Buyurtma ma’lumotlari</h2><button class="x" onclick="openCart()">×</button></div><div class="notice">Buyurtmangiz Jerry operatoriga yuboriladi. Operator siz bilan bog‘lanib, yetkazib berish va to‘lovni tasdiqlaydi.</div><form id="checkoutForm"><label class="label">Ism-familiya</label><input class="field" name="name" required maxlength="100" value="${esc(n)}" placeholder="Ismingiz"><label class="label">Telefon raqam</label><input class="field" name="phone" required maxlength="25" placeholder="+998 90 123 45 67"><label class="label">Yetkazib berish manzili</label><textarea class="field" name="address" required maxlength="500" rows="2" placeholder="Shahar, tuman, ko‘cha, uy"></textarea><label class="label">To‘lov usuli</label><select class="field" name="payment"><option value="Naqd pul (yetkazilganda)">Naqd pul (yetkazilganda)</option><option value="Karta / o‘tkazma (operator bilan)">Karta / o‘tkazma (operator bilan)</option></select><label class="label">Izoh (ixtiyoriy)</label><textarea class="field" name="comment" maxlength="500" rows="2" placeholder="Qo‘shimcha ma’lumot"></textarea><div class="row between" style="margin:14px 0"><b>Jami to‘lov</b><b>${money(entries.reduce((a,x)=>a+x.qty*x.product.price,0))}</b></div><button class="primary" type="submit">✓ Buyurtmani yuborish</button></form>`);$('checkoutForm').addEventListener('submit',submitOrder);}
async function submitOrder(e){e.preventDefault();if(!initData){toast('Buyurtma uchun Telegram ichidan oching');return;}const f=new FormData(e.target);const payload={customer:{name:f.get('name'),phone:f.get('phone'),address:f.get('address'),comment:f.get('comment')},payment_method:f.get('payment'),items:Object.values(cart).map(x=>({product_id:x.product.id,quantity:x.qty}))};const btn=e.target.querySelector('button[type=submit]');btn.disabled=true;btn.textContent='Yuborilmoqda...';try{const result=await api('/api/checkout',{method:'POST',body:JSON.stringify(payload)});cart={};updateCart();closeModal();toast('Buyurtma #'+result.order_id+' qabul qilindi!');if(tg){tg.HapticFeedback?.notificationOccurred('success');}loadCatalog();}catch(err){toast(err.message);btn.disabled=false;btn.textContent='✓ Buyurtmani yuborish';}}
async function loadMyOrders(){if(!initData){$('myOrders').innerHTML='<div class="empty">Buyurtmalarni ko‘rish uchun Telegram ichidan oching.</div>';return;}try{const orders=await api('/api/my-orders');$('myOrders').innerHTML=orders.length?orders.map(o=>orderCard(o,false)).join(''):'<div class="empty"><div class="big">📦</div>Sizda hali buyurtmalar yo‘q.</div>';}catch(e){$('myOrders').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}}
function orderCard(o,admin){const items=Array.isArray(o.items)?o.items:[];return `<article class="order"><div class="row between"><h3>Buyurtma #${o.id}</h3><span class="status">${esc(o.status)}</span></div><p>${items.map(i=>esc(i.title)+' × '+i.quantity).join(' · ')}</p><p><b style="color:var(--text)">${money(o.total)}</b> · ${new Date(o.created_at).toLocaleString('uz-UZ')}</p>${admin?`<p>${esc(o.customer_name)} · ${esc(o.phone)}<br>${esc(o.address)}<br>${esc(o.payment_method)}${o.comment?'<br>Izoh: '+esc(o.comment):''}<br>User ID: ${o.tg_user_id}</p><select class="field" onchange="changeOrderStatus(${o.id},this.value)">${['Yangi','Tasdiqlandi','Tayyorlanmoqda','Yetkazildi','Bekor qilindi'].map(s=>`<option ${s===o.status?'selected':''}>${s}</option>`).join('')}</select>`:o.status==='Yangi'?`<button class="danger" onclick="cancelMyOrder(${o.id})">Buyurtmani bekor qilish</button>`:''}</article>`;}

async function loadAdmin(){if(!isAdmin)return;try{const d=await api('/api/admin/dashboard');adminProductRows=d.products;$('stats').innerHTML=`<div class="stat"><b>${d.stats.products}</b><span>Mahsulot</span></div><div class="stat"><b>${d.stats.orders}</b><span>Buyurtma</span></div><div class="stat"><b>${money(d.stats.revenue)}</b><span>Yetkazilgan savdo</span></div>`;$('adminProducts').innerHTML=d.products.length?d.products.map(p=>`<div class="panel row between"><div style="min-width:0"><b>${esc(p.title)}</b><div class="tiny muted">${money(p.price)} · Ombor: ${p.stock} · ${p.is_active?'Faol':'Yashirin'}</div></div><div class="row"><button class="secondary" onclick="openProductForm(${p.id})">✎</button><button class="danger" onclick="deleteProduct(${p.id})">×</button></div></div>`).join(''):'<div class="empty">Mahsulot qo‘shilmagan.</div>';$('adminOrders').innerHTML=d.orders.length?d.orders.map(o=>orderCard(o,true)).join(''):'<div class="empty">Buyurtmalar hali yo‘q.</div>';}catch(e){toast(e.message);}}
function openProductForm(id){const p=adminProductRows.find(x=>x.id===id)||products.find(x=>x.id===id)||null;openModal(`<div class="row between"><h2>${p?'Mahsulotni tahrirlash':'Yangi mahsulot'}</h2><button class="x" onclick="closeModal()">×</button></div><form id="productForm"><label class="label">Nomi</label><input class="field" name="title" required maxlength="120" value="${esc(p?.title||'')}" placeholder="Masalan: Jerry G5 Wireless"><label class="label">Kategoriya</label><input class="field" name="category" required maxlength="60" value="${esc(p?.category||'Gaming')}" placeholder="Gaming / Office / Wireless"><label class="label">Narxi (so‘m)</label><input class="field" name="price" type="number" min="0" step="1000" required value="${p?.price??''}" placeholder="250000"><label class="label">Ombordagi soni</label><input class="field" name="stock" type="number" min="0" step="1" required value="${p?.stock??0}"><label class="label">Rasm URL (https://)</label><input class="field" name="image_url" type="url" value="${esc(p?.image_url||'')}" placeholder="https://... (ixtiyoriy)"><label class="label">Tavsif</label><textarea class="field" name="description" rows="3" maxlength="1000">${esc(p?.description||'')}</textarea><button class="primary">Saqlash</button></form>`);$('productForm').addEventListener('submit',async e=>{e.preventDefault();const f=new FormData(e.target);const body={id:p?.id||null,title:f.get('title'),category:f.get('category'),price:Number(f.get('price')),stock:Number(f.get('stock')),image_url:f.get('image_url'),description:f.get('description')};try{await api('/api/admin/products',{method:'POST',body:JSON.stringify(body)});closeModal();await loadCatalog();await loadAdmin();toast('Mahsulot saqlandi');}catch(err){toast(err.message);}});}
async function deleteProduct(id){if(!confirm('Mahsulotni katalogdan yashirasizmi?'))return;try{await api('/api/admin/products/'+id,{method:'DELETE'});await loadCatalog();await loadAdmin();toast('Mahsulot yashirildi');}catch(e){toast(e.message);}}
async function changeOrderStatus(id,status){try{await api('/api/admin/orders/'+id,{method:'PATCH',body:JSON.stringify({status})});await loadAdmin();toast('Buyurtma holati yangilandi');}catch(e){toast(e.message);}}
async function cancelMyOrder(id){if(!confirm('Buyurtmani bekor qilmoqchimisiz?'))return;try{await api('/api/my-orders/'+id+'/cancel',{method:'PATCH',body:JSON.stringify({})});await loadMyOrders();await loadCatalog();toast('Buyurtma bekor qilindi');}catch(e){toast(e.message);}}
init();
</script>
</body>
</html>'''


# --------------------------------- Schemas -----------------------------------

class SessionIn(BaseModel):
    pass


class CustomerIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    phone: str = Field(min_length=7, max_length=25)
    address: str = Field(min_length=5, max_length=500)
    comment: str = Field(default="", max_length=500)


class CartItemIn(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=50)


class CheckoutIn(BaseModel):
    customer: CustomerIn
    items: list[CartItemIn] = Field(min_length=1, max_length=30)
    payment_method: str = Field(min_length=3, max_length=100)


class ProductIn(BaseModel):
    id: int | None = None
    title: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=1000)
    category: str = Field(default="Sichqonchalar", min_length=2, max_length=60)
    price: int = Field(ge=0, le=10**12)
    stock: int = Field(ge=0, le=1_000_000)
    image_url: str = Field(default="", max_length=1000)


class StatusIn(BaseModel):
    status: str = Field(min_length=3, max_length=30)


# ----------------------------- Core utilities --------------------------------

async def require_pool() -> asyncpg.Pool:
    if pool is None:
        raise HTTPException(status_code=503, detail="Ma’lumotlar bazasi hozircha tayyor emas")
    return pool


def validate_telegram_init_data(init_data: str) -> dict[str, Any]:
    if not BOT_TOKEN:
        raise HTTPException(status_code=503, detail="BOT_TOKEN sozlanmagan")
    if not init_data or len(init_data) > 20_000:
        raise HTTPException(status_code=401, detail="Telegram sessiyasi topilmadi. Mini App’ni Telegram ichidan oching.")
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        received_hash = pairs.pop("hash", None)
        if not received_hash:
            raise ValueError("hash missing")
        data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated_hash, received_hash):
            raise ValueError("signature mismatch")
        auth_date = int(pairs.get("auth_date", "0"))
        now = int(time.time())
        if auth_date <= 0 or auth_date > now + 60 or now - auth_date > 86_400:
            raise ValueError("expired initData")
        user = json.loads(pairs.get("user", "{}"))
        if not isinstance(user, dict) or not user.get("id"):
            raise ValueError("user missing")
        user["id"] = int(user["id"])
        return user
    except HTTPException:
        raise
    except Exception as exc:
        log.info("Rejected Mini App initData: %s", exc)
        raise HTTPException(status_code=401, detail="Telegram ma’lumotlari tasdiqlanmadi. Botni qayta oching.") from exc


async def auth_user(request: Request) -> dict[str, Any]:
    raw = request.headers.get("X-Telegram-Init-Data", "")
    return validate_telegram_init_data(raw)


async def admin_user(request: Request) -> dict[str, Any]:
    user = await auth_user(request)
    if not ADMIN_ID or user["id"] != ADMIN_ID:
        raise HTTPException(status_code=403, detail="Bu bo‘lim faqat administrator uchun")
    return user


def row_to_order(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    if isinstance(data.get("items"), str):
        data["items"] = json.loads(data["items"])
    data["created_at"] = data["created_at"].isoformat()
    return data


def app_web_url() -> str:
    return APP_URL + "/app"


def webapp_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🛍 Jerry do‘konini ochish", web_app=WebAppInfo(url=app_web_url()))
    ]])


# ------------------------------- Bot handlers --------------------------------

@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    name = html.escape(message.from_user.first_name or "do‘st")
    await message.answer(
        f"👋 Assalomu alaykum, <b>{name}</b>!\n\n"
        f"🖱 <b>{html.escape(STORE_NAME)}</b> — kompyuter sichqonchalari do‘koni.\n"
        "Katalogni ko‘rish, savatchaga mahsulot qo‘shish va buyurtma berish uchun pastdagi tugmani bosing.",
        reply_markup=webapp_keyboard(),
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    text = (
        "<b>Jerry bot — yordam</b>\n\n"
        "/start — do‘konni ochish\n"
        "/myorders — buyurtmalaringiz tarixi\n"
        "/help — yordam\n"
        "Savolingiz bo‘lsa, shu chatga xabar yuboring — operatorga yetkaziladi."
    )
    if message.from_user and message.from_user.id == ADMIN_ID:
        text += "\n\n<b>Administrator:</b>\n/admin — boshqaruv paneli\n/reply USER_ID xabar — mijozga javob"
    await message.answer(text, reply_markup=webapp_keyboard())


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        await message.answer("⛔ Bu buyruq faqat administrator uchun.")
        return
    await message.answer("⚙️ <b>Jerry boshqaruv paneli</b>\nMahsulotlar va buyurtmalarni boshqarish uchun Mini App’ni oching.", reply_markup=webapp_keyboard())


@router.message(Command("myorders"))
async def cmd_myorders(message: Message) -> None:
    if not message.from_user:
        return
    db = await require_pool()
    rows = await db.fetch(
        "SELECT id, items, total, status, created_at FROM orders WHERE tg_user_id=$1 ORDER BY created_at DESC LIMIT 10",
        message.from_user.id,
    )
    if not rows:
        await message.answer("Sizda hozircha buyurtmalar yo‘q.", reply_markup=webapp_keyboard())
        return
    lines = ["<b>Oxirgi buyurtmalaringiz:</b>"]
    for row in rows:
        items = row["items"] if isinstance(row["items"], list) else json.loads(row["items"])
        item_text = ", ".join(f"{html.escape(str(i['title']))} × {i['quantity']}" for i in items)
        lines.append(
            f"\n<b>#{row['id']}</b> — {html.escape(row['status'])}\n"
            f"{item_text}\nJami: <b>{row['total']:,} so‘m</b>"
        )
    await message.answer("\n".join(lines), reply_markup=webapp_keyboard())


@router.message(Command("reply"))
async def cmd_reply(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Format: <code>/reply USER_ID xabar matni</code>")
        return
    try:
        target_id = int(parts[1])
        await bot.send_message(target_id, "💬 <b>Jerry operatoridan javob:</b>\n" + html.escape(parts[2]))
        await message.answer("✅ Xabar mijozga yuborildi.")
    except Exception as exc:
        log.warning("Admin reply failed: %s", exc)
        await message.answer("❌ Xabar yuborilmadi. User ID to‘g‘riligini tekshiring.")


@router.message(F.text)
async def support_text(message: Message) -> None:
    if not message.from_user or message.from_user.id == ADMIN_ID or (message.text or "").startswith("/"):
        return
    if ADMIN_ID and bot:
        user = message.from_user
        label = f"{user.full_name} (@{user.username})" if user.username else user.full_name
        try:
            await bot.send_message(
                ADMIN_ID,
                "📩 <b>Yangi mijoz xabari</b>\n"
                f"Mijoz: {html.escape(label)}\nUser ID: <code>{user.id}</code>\n\n"
                f"{html.escape(message.text or '')}\n\n"
                f"Javob: <code>/reply {user.id} xabar</code>",
            )
            await message.answer("✅ Xabaringiz operatorga yuborildi. Tez orada javob beramiz.")
        except Exception:
            await message.answer("Xabarni yuborishda xatolik bo‘ldi. Birozdan so‘ng qayta urinib ko‘ring.")


@router.message()
async def support_non_text(message: Message) -> None:
    if not message.from_user or message.from_user.id == ADMIN_ID or not bot or not ADMIN_ID:
        return
    user = message.from_user
    try:
        await bot.send_message(
            ADMIN_ID,
            f"📩 <b>Mijozdan media/xabar</b>\n{html.escape(user.full_name)} · User ID: <code>{user.id}</code>\n"
            f"Javob: <code>/reply {user.id} xabar</code>",
        )
        await bot.copy_message(ADMIN_ID, message.chat.id, message.message_id)
        await message.answer("✅ Xabaringiz operatorga yuborildi.")
    except Exception:
        log.exception("Failed to forward customer media")
        await message.answer("Xabarni yuborishda xatolik bo‘ldi. Qayta urinib ko‘ring.")


# ------------------------------- FastAPI app ---------------------------------

@asynccontextmanager
async def lifespan(application: FastAPI):
    global bot, pool
    missing = [key for key, value in {
        "BOT_TOKEN": BOT_TOKEN,
        "ADMIN_ID": ADMIN_ID_RAW,
        "DATABASE_URL": DATABASE_URL,
        "Render public URL": APP_URL,
    }.items() if not value]
    if missing:
        raise RuntimeError("Render Environment Variables yetishmayapti: " + ", ".join(missing))
    if ADMIN_ID <= 0:
        raise RuntimeError("ADMIN_ID faqat raqamli Telegram ID bo‘lishi kerak")

    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5, command_timeout=60)
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA_SQL)

    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await bot.set_my_commands([
        BotCommand(command="start", description="Jerry do‘konini ochish"),
        BotCommand(command="myorders", description="Buyurtmalarim"),
        BotCommand(command="help", description="Yordam"),
    ])
    await bot.set_chat_menu_button(
        menu_button=MenuButtonWebApp(text="Jerry Shop", web_app=WebAppInfo(url=app_web_url()))
    )
    await bot.set_webhook(
        url=APP_URL + "/telegram/webhook",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=dp.resolve_used_update_types(),
        drop_pending_updates=False,
    )
    log.info("Jerry Shop started. Mini App: %s", app_web_url())
    try:
        yield
    finally:
        if bot:
            # Keep the webhook registered during Render restarts/deploys.
            # The next instance re-registers the same URL and secret at startup.
            await bot.session.close()
        if pool:
            await pool.close()


app = FastAPI(title="Jerry Shop Telegram Bot", version="1.0.0", lifespan=lifespan)


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse(url="/app")


@app.get("/health")
async def health():
    return {"ok": True, "service": "Jerry Shop"}


@app.get("/app", response_class=HTMLResponse, include_in_schema=False)
async def mini_app():
    return HTMLResponse(MINI_APP_HTML)


@app.get("/api/catalog")
async def catalog():
    db = await require_pool()
    rows = await db.fetch(
        "SELECT id, title, description, category, price, stock, image_url "
        "FROM products WHERE is_active=TRUE ORDER BY created_at DESC, id DESC"
    )
    return [dict(row) for row in rows]


@app.post("/api/session")
async def session_info(request: Request):
    user = await auth_user(request)
    return {
        "id": user["id"],
        "first_name": user.get("first_name", ""),
        "username": user.get("username", ""),
        "is_admin": user["id"] == ADMIN_ID,
    }


@app.post("/api/checkout")
async def checkout(data: CheckoutIn, request: Request):
    user = await auth_user(request)
    db = await require_pool()
    phone = data.customer.phone.strip()
    if not re.fullmatch(r"[+()0-9\-\s]{7,25}", phone):
        raise HTTPException(status_code=422, detail="Telefon raqamini to‘g‘ri kiriting")
    if data.payment_method not in {"Naqd pul (yetkazilganda)", "Karta / o‘tkazma (operator bilan)"}:
        raise HTTPException(status_code=422, detail="To‘lov usuli noto‘g‘ri")

    quantities: dict[int, int] = {}
    for item in data.items:
        quantities[item.product_id] = quantities.get(item.product_id, 0) + item.quantity
    if any(q > 50 for q in quantities.values()):
        raise HTTPException(status_code=422, detail="Bitta mahsulotdan 50 tadan ortiq buyurtma qilib bo‘lmaydi")

    order_items: list[dict[str, Any]] = []
    total = 0
    try:
        async with db.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch(
                    "SELECT id, title, price, stock, is_active FROM products WHERE id = ANY($1::bigint[]) FOR UPDATE",
                    list(quantities.keys()),
                )
                product_map = {int(r["id"]): r for r in rows}
                for product_id, quantity in quantities.items():
                    product = product_map.get(product_id)
                    if not product or not product["is_active"]:
                        raise HTTPException(status_code=409, detail="Mahsulotlardan biri endi mavjud emas. Katalogni yangilang.")
                    if product["stock"] < quantity:
                        raise HTTPException(status_code=409, detail=f"{product['title']} mahsulotidan omborda yetarli qolmagan")
                    item_price = int(product["price"])
                    order_items.append({
                        "product_id": product_id,
                        "title": product["title"],
                        "price": item_price,
                        "quantity": quantity,
                    })
                    total += item_price * quantity
                for product_id, quantity in quantities.items():
                    await conn.execute(
                        "UPDATE products SET stock=stock-$1, updated_at=NOW() WHERE id=$2",
                        quantity, product_id,
                    )
                username = str(user.get("username") or "")
                order_id = await conn.fetchval(
                    "INSERT INTO orders (tg_user_id, username, customer_name, phone, address, comment, payment_method, items, total) "
                    "VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9) RETURNING id",
                    user["id"], username, data.customer.name.strip(), phone,
                    data.customer.address.strip(), data.customer.comment.strip(),
                    data.payment_method, json.dumps(order_items, ensure_ascii=False), total,
                )
    except HTTPException:
        raise

    # A Telegram notification failure must not undo a committed order.
    if bot:
        lines = [
            f"🛒 <b>Yangi buyurtma #{order_id}</b>",
            f"Mijoz: {html.escape(data.customer.name.strip())}",
            f"Telefon: {html.escape(phone)}",
            f"Manzil: {html.escape(data.customer.address.strip())}",
            f"To‘lov: {html.escape(data.payment_method)}",
            "",
        ]
        for item in order_items:
            lines.append(f"• {html.escape(item['title'])} × {item['quantity']} — {item['price'] * item['quantity']:,} so‘m")
        lines += ["", f"<b>Jami: {total:,} so‘m</b>", f"Telegram ID: <code>{user['id']}</code>"]
        if data.customer.comment.strip():
            lines.append("Izoh: " + html.escape(data.customer.comment.strip()))
        try:
            await bot.send_message(ADMIN_ID, "\n".join(lines))
            await bot.send_message(user["id"], f"✅ Buyurtmangiz <b>#{order_id}</b> qabul qilindi. Operator tez orada siz bilan bog‘lanadi.")
        except Exception:
            log.exception("Could not send order notification for order %s", order_id)
    return {"ok": True, "order_id": order_id, "total": total}


@app.get("/api/my-orders")
async def my_orders(request: Request):
    user = await auth_user(request)
    db = await require_pool()
    rows = await db.fetch(
        "SELECT id, items, total, status, created_at FROM orders WHERE tg_user_id=$1 ORDER BY created_at DESC LIMIT 30",
        user["id"],
    )
    return [row_to_order(row) for row in rows]


@app.patch("/api/my-orders/{order_id}/cancel")
async def cancel_my_order(order_id: int, request: Request):
    user = await auth_user(request)
    db = await require_pool()
    async with db.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT status,items FROM orders WHERE id=$1 AND tg_user_id=$2 FOR UPDATE",
                order_id, user["id"],
            )
            if not row:
                raise HTTPException(status_code=404, detail="Buyurtma topilmadi")
            if row["status"] != "Yangi":
                raise HTTPException(status_code=409, detail="Buyurtma faqat operator tasdiqlashidan oldin bekor qilinadi")
            items = row["items"] if isinstance(row["items"], list) else json.loads(row["items"])
            for item in items:
                await conn.execute(
                    "UPDATE products SET stock=stock+$1, updated_at=NOW() WHERE id=$2",
                    int(item["quantity"]), int(item["product_id"]),
                )
            await conn.execute(
                "UPDATE orders SET status='Bekor qilindi', updated_at=NOW() WHERE id=$1",
                order_id,
            )
    if bot:
        try:
            await bot.send_message(ADMIN_ID, f"⚠️ Mijoz <b>#{order_id}</b> buyurtmasini bekor qildi.")
        except Exception:
            log.exception("Could not notify admin about canceled order %s", order_id)
    return {"ok": True}


@app.get("/api/admin/dashboard")
async def admin_dashboard(request: Request):
    await admin_user(request)
    db = await require_pool()
    async with db.acquire() as conn:
        stats = await conn.fetchrow(
            "SELECT (SELECT COUNT(*) FROM products WHERE is_active=TRUE) AS products, "
            "(SELECT COUNT(*) FROM orders) AS orders, "
            "(SELECT COALESCE(SUM(total),0) FROM orders WHERE status='Yetkazildi') AS revenue"
        )
        product_rows = await conn.fetch(
            "SELECT id,title,description,category,price,stock,image_url,is_active FROM products ORDER BY id DESC LIMIT 200"
        )
        order_rows = await conn.fetch(
            "SELECT id,tg_user_id,username,customer_name,phone,address,comment,payment_method,items,total,status,created_at "
            "FROM orders ORDER BY created_at DESC LIMIT 100"
        )
    return {
        "stats": dict(stats),
        "products": [dict(r) for r in product_rows],
        "orders": [row_to_order(r) for r in order_rows],
    }


@app.post("/api/admin/products")
async def save_product(data: ProductIn, request: Request):
    await admin_user(request)
    db = await require_pool()
    image_url = data.image_url.strip()
    if image_url and not re.match(r"^https://", image_url, re.IGNORECASE):
        raise HTTPException(status_code=422, detail="Rasm havolasi https:// bilan boshlanishi kerak")
    if data.id:
        result = await db.execute(
            "UPDATE products SET title=$1, description=$2, category=$3, price=$4, stock=$5, image_url=$6, is_active=TRUE, updated_at=NOW() WHERE id=$7",
            data.title.strip(), data.description.strip(), data.category.strip(), data.price,
            data.stock, image_url, data.id,
        )
        if result == "UPDATE 0":
            raise HTTPException(status_code=404, detail="Mahsulot topilmadi")
        return {"ok": True, "id": data.id}
    product_id = await db.fetchval(
        "INSERT INTO products(title,description,category,price,stock,image_url) VALUES($1,$2,$3,$4,$5,$6) RETURNING id",
        data.title.strip(), data.description.strip(), data.category.strip(), data.price,
        data.stock, image_url,
    )
    return {"ok": True, "id": product_id}


@app.delete("/api/admin/products/{product_id}")
async def hide_product(product_id: int, request: Request):
    await admin_user(request)
    db = await require_pool()
    result = await db.execute(
        "UPDATE products SET is_active=FALSE, updated_at=NOW() WHERE id=$1",
        product_id,
    )
    if result == "UPDATE 0":
        raise HTTPException(status_code=404, detail="Mahsulot topilmadi")
    return {"ok": True}


@app.patch("/api/admin/orders/{order_id}")
async def update_order(order_id: int, data: StatusIn, request: Request):
    await admin_user(request)
    allowed = {"Yangi", "Tasdiqlandi", "Tayyorlanmoqda", "Yetkazildi", "Bekor qilindi"}
    if data.status not in allowed:
        raise HTTPException(status_code=422, detail="Buyurtma holati noto‘g‘ri")
    db = await require_pool()
    async with db.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT status,items,tg_user_id FROM orders WHERE id=$1 FOR UPDATE", order_id)
            if not row:
                raise HTTPException(status_code=404, detail="Buyurtma topilmadi")
            previous = row["status"]
            if data.status == "Bekor qilindi" and previous != "Bekor qilindi":
                items = row["items"] if isinstance(row["items"], list) else json.loads(row["items"])
                for item in items:
                    await conn.execute(
                        "UPDATE products SET stock=stock+$1, updated_at=NOW() WHERE id=$2",
                        int(item["quantity"]), int(item["product_id"]),
                    )
            elif previous == "Bekor qilindi" and data.status != "Bekor qilindi":
                # Do not silently re-open a canceled order: stock may have been sold meanwhile.
                raise HTTPException(status_code=409, detail="Bekor qilingan buyurtmani qayta ochib bo‘lmaydi. Yangi buyurtma yarating.")
            await conn.execute("UPDATE orders SET status=$1, updated_at=NOW() WHERE id=$2", data.status, order_id)
            customer_id = int(row["tg_user_id"])
    if bot and previous != data.status:
        try:
            await bot.send_message(
                customer_id,
                f"📦 <b>#{order_id} buyurtmangiz holati yangilandi:</b> {html.escape(data.status)}",
            )
        except Exception:
            log.exception("Could not notify customer about order status %s", order_id)
    return {"ok": True}


@app.post("/telegram/webhook", include_in_schema=False)
async def telegram_webhook(request: Request, x_telegram_bot_api_secret_token: str = Header(default="")):
    if not hmac.compare_digest(x_telegram_bot_api_secret_token, WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")
    if not bot:
        raise HTTPException(status_code=503, detail="Bot is not ready")
    try:
        payload = await request.json()
        update = Update.model_validate(payload, context={"bot": bot})
        await dp.feed_update(bot, update)
        return JSONResponse({"ok": True})
    except Exception:
        log.exception("Failed to process Telegram update")
        # Return 200 to avoid endless retries for malformed/unprocessable payloads.
        return JSONResponse({"ok": False})
