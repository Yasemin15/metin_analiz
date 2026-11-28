"""Akıllı Kaynak Asistanı (sade sürüm)
Akış: URL gir -> BeautifulSoup ve Selenium ile metni çek -> yöntemleri karşılaştır
      -> yerel özet (yapay zekasız) -> LLM (büyük dil modeli) analizi
"""
import re
import shutil
import time
from collections import Counter

import requests
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(page_title="Akıllı Kaynak Asistanı", page_icon="⚡", layout="wide")

# ================= 1) AYARLAR =================
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"}
GEREKSIZ = {"ve", "ile", "bir", "bu", "için", "olan", "gibi", "daha", "çok", "ise", "her", "veya",
            "ama", "da", "de", "ki", "mi", "olarak", "göre", "the", "and", "of", "to", "in", "is", "for"}
# Bir sayfada bu ifadeler varsa ve metin kısaysa, muhtemelen engel/hata sayfasıdır
ENGEL_IZLERI = ("too many requests", "error: 429", "access denied", "403 forbidden", "captcha",
                "are you a robot", "unusual traffic", "request blocked", "edgesuite", "reference #",
                "just a moment", "attention required", "enable javascript and cookies", "cloudflare")
# Gemini, Groq ve OpenAI aynı yöntemle konuşulur; sadece adres ve model adı değişir.
# Model adları zamanla değişir: hata alırsan sağlayıcının sitesinden güncel adı bulup yaz.
SAGLAYICILAR = {
    "Google Gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash"),
    "Groq": ("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "OpenAI": ("https://api.openai.com/v1", "gpt-4o-mini"),
}


# ================= 2) WEB SCRAPING =================
def yontem_bs4(url):
    """Yöntem 1: Sayfanın hazır HTML'ini indirir (hızlı)."""
    r = requests.get(url, headers=HEADERS, timeout=15)
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding or "utf-8"
    return r.text


def yontem_selenium(url):
    """Yöntem 2: Gerçek bir Chrome açar, JavaScript'in yüklenmesini bekler (yavaş ama güçlü)."""
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service

    ayar = Options()
    for a in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"):
        ayar.add_argument(a)
    for ad in ("chromium", "chromium-browser", "google-chrome"):  # sunucuda Chromium burada olur
        if shutil.which(ad):
            ayar.binary_location = shutil.which(ad)
            break
    surucu = shutil.which("chromedriver")
    tarayici = webdriver.Chrome(service=Service(surucu) if surucu else Service(), options=ayar)
    try:
        tarayici.set_page_load_timeout(30)
        tarayici.get(url)
        time.sleep(3)  # JavaScript içeriği doldursun diye bekle
        return tarayici.page_source
    finally:
        tarayici.quit()


def temizle(html):
    """HTML'den sadece okunabilir yazıyı alır (menü, reklam, kod atılır)."""
    soup = BeautifulSoup(html, "html.parser")
    for etiket in soup(["script", "style", "noscript", "nav", "footer", "aside", "header", "form"]):
        etiket.decompose()
    kutu = soup.find("article") or soup.find("main") or soup.body or soup
    parcalar = [p.get_text(" ", strip=True) for p in kutu.find_all(["h1", "h2", "h3", "p", "li"])]
    parcalar = [p for p in parcalar if len(p) > 30]
    if not parcalar:  # sayfada <p> yoksa düz satırlara bak
        parcalar = [s.strip() for s in kutu.get_text("\n").splitlines() if len(s.strip()) > 30]
    return "\n".join(dict.fromkeys(parcalar))[:20000]  # tekrarları sil, çok uzunsa kes


def cek(isim, fonksiyon, url):
    """Bir yöntemi çalıştırır, süreyi ölçer, hata olursa saklamaz."""
    baslangic = time.time()
    try:
        metin = temizle(fonksiyon(url))
        if len(metin) < 1500 and any(k in metin.lower() for k in ENGEL_IZLERI):
            hata = "Site bizi engelledi (hata sayfası geldi). Başka bir URL dene."
        elif len(metin) < 150:
            hata = "Çok az metin geldi (sayfa JavaScript ile yükleniyor ya da engelliyor olabilir)"
        else:
            hata = ""
    except Exception as e:
        metin, hata = "", f"{type(e).__name__}: {str(e)[:120]}"
    return {"isim": isim, "metin": metin, "sure": round(time.time() - baslangic, 1), "hata": hata}


# ================= 3) YEREL ÖZET (yapay zekasız) =================
def kelimeler(yazi):
    yazi = yazi.replace("İ", "i").replace("I", "ı").lower()
    return [k for k in re.findall(r"\w+", yazi) if len(k) > 2 and k not in GEREKSIZ]


def yerel_ozet(metin, adet=3):
    """Sık geçen kelimeleri çok içeren cümleler önemlidir: onları seçer."""
    cumleler = [c.strip() for c in re.split(r"(?<=[.!?])\s+|\n", metin) if len(c.strip()) > 20]
    sayac = Counter(k for c in cumleler for k in kelimeler(c))
    puanlar = []
    for sira, c in enumerate(cumleler):
        k = kelimeler(c)
        if k:
            puanlar.append((sum(sayac[x] for x in k) / len(k) ** 0.4, sira))
    en_iyiler = sorted(sorted(puanlar, reverse=True)[:adet], key=lambda x: x[1])
    return " ".join(cumleler[sira] for _, sira in en_iyiler), sayac.most_common(8)


# ================= 4) LLM ANALİZİ =================
def llm_analiz(metin, anahtar, adres, model):
    istek = (
        "Aşağıdaki web sayfası metnini Türkçe analiz et. Sadece metindeki bilgilere dayan, uydurma. "
        "Şu başlıkları kullan: ### Özet (3-4 cümle), ### Ana Noktalar (4-5 madde), "
        "### Ton ve Amaç (1-2 cümle), ### Anahtar Konular (5 etiket).\n\nMETİN:\n" + metin[:12000]
    )
    r = requests.post(
        adres + "/chat/completions",
        headers={"Authorization": f"Bearer {anahtar}", "Content-Type": "application/json"},
        json={"model": model, "messages": [{"role": "user", "content": istek}], "temperature": 0.3},
        timeout=90,
    )
    if r.status_code != 200:
        raise RuntimeError(f"API hatası {r.status_code}: {r.text[:300]}")
    return r.json()["choices"][0]["message"]["content"]


# ================= 5) EKRAN =================
st.title("⚡ Akıllı Kaynak Asistanı")
st.caption("Web scraping (BeautifulSoup + Selenium) → karşılaştırma → yerel özet → LLM analizi")

with st.sidebar:
    st.subheader("🤖 LLM Ayarları")
    saglayici = st.selectbox("Sağlayıcı", list(SAGLAYICILAR))
    adres, varsayilan_model = SAGLAYICILAR[saglayici]
    model = st.text_input("Model adı", value=varsayilan_model, key=f"model_{saglayici}")
    try:
        gizli = st.secrets.get("LLM_API_KEY", "")
    except Exception:
        gizli = ""
    anahtar = st.text_input("API anahtarı", type="password", value=gizli).strip()
    st.caption("Anahtar yoksa yerel özet yine çalışır.")

url = st.text_input("Web sayfası adresi (URL)", value="https://quotes.toscrape.com/js/")
selenium_ac = st.checkbox("Selenium'u da çalıştır (yavaş, ama JavaScript sayfalarını okur)", value=True)
st.caption("Deneme: quotes.toscrape.com/js/ → BeautifulSoup boş döner, Selenium içeriği alır. Vikipedi gibi bazı siteler sunucu isteklerini engeller.")

if st.button("Çek ve Karşılaştır", type="primary") and url.strip():
    if not url.startswith("http"):
        url = "https://" + url.strip()
    with st.spinner("Sayfa çekiliyor..."):
        sonuclar = [cek("BeautifulSoup", yontem_bs4, url)]
        if selenium_ac:
            sonuclar.append(cek("Selenium", yontem_selenium, url))
    st.session_state["sonuclar"] = sonuclar
    st.session_state["llm"] = None

with st.expander("Site engelliyorsa: metni kendim yapıştırayım"):
    elle = st.text_area("Analiz edilecek metin", height=150)
    if st.button("Bu metni analiz et"):
        if len(elle.strip()) < 150:
            st.warning("En az birkaç cümlelik metin yapıştır.")
        else:
            st.session_state["sonuclar"] = [{"isim": "Elle yapıştırılan metin", "metin": elle.strip(),
                                             "sure": 0.0, "hata": ""}]
            st.session_state["llm"] = None

sonuclar = st.session_state.get("sonuclar")
if sonuclar:
    st.subheader("⚖️ Yöntem Karşılaştırması")
    st.dataframe([{"Yöntem": s["isim"], "Süre (sn)": s["sure"], "Karakter": len(s["metin"]),
                   "Durum": "✅ Başarılı" if not s["hata"] else "❌ " + s["hata"]} for s in sonuclar],
                 hide_index=True)

    basarili = [s for s in sonuclar if not s["hata"]]
    if not basarili:
        st.error("Hiçbir yöntem metin çekemedi. Başka bir URL dene.")
        st.stop()

    secim = st.selectbox("Analiz için hangi yöntemin metni kullanılsın?", [s["isim"] for s in basarili])
    metin = next(s["metin"] for s in basarili if s["isim"] == secim)
    with st.expander("Çekilen metnin ilk 600 karakteri"):
        st.write(metin[:600])

    sol, sag = st.columns(2)
    with sol:
        st.subheader("📌 Yerel Özet")
        st.caption("Yapay zeka yok: kelime sıklığına göre en önemli cümleler seçilir.")
        ozet, anahtar_kelimeler = yerel_ozet(metin)
        st.info(ozet)
        st.write("**Anahtar kelimeler:** " + ", ".join(f"{k} ({n})" for k, n in anahtar_kelimeler))
    with sag:
        st.subheader("🤖 LLM Analizi")
        st.caption("Metin büyük dil modeline gönderilir.")
        if st.button("LLM ile Analiz Et"):
            if not anahtar:
                st.warning("Sol menüden API anahtarını gir.")
            else:
                try:
                    with st.spinner("LLM düşünüyor..."):
                        st.session_state["llm"] = llm_analiz(metin, anahtar, adres, model)
                except Exception as e:
                    st.error(f"LLM çağrısı başarısız: {e}")
        st.markdown(st.session_state.get("llm") or "Henüz LLM analizi yapılmadı.")
