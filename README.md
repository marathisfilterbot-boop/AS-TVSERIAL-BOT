# 🎬 TV Serial AutoFilter Bot

टीव्ही सिरीयल फाइल चॅनेल आणि ग्रुप्ससाठी Python (Pyrofork + MongoDB) Telegram ऑटो-फिल्टर बॉट.
१ लाखाहून जास्त फाइल्स हाताळण्यासाठी बनवलेला आहे.

## वैशिष्ट्ये
- **सर्च**: ग्रुप आणि PM मध्ये सिरीयलचे नाव पाठवा → बटणांमध्ये फाइल्स. `anupama s01e05 720p hindi`, `anupama 21 november 2026` असेही चालते.
- **TV सिरीयल पार्सर**: फाइलनावातून season, episode, **एअर-डेट** (दैनिक मालिका), quality, year, language (मराठी/हिंदी/तमिळ…) काढतो.
- **Spell check**: नाव चुकल्यास "Did you mean" सूचना (देवनागरी सुद्धा).
- **फिल्टर बटणे**: Language / Season / Episode / Quality / Year.
- **इंडेक्सिंग**: चॅनेल कनेक्ट → जुन्या फाइल्स `/index` (२०० च्या बॅचमध्ये, प्रोग्रेस + Cancel), नवीन पोस्ट आपोआप इंडेक्स.
- **/settings मेनू**: Clone bots, Multi-DB, Premium, Referral, Force-sub, Join-request, Auto-approve, Shortener, Token verify, PM search, Auto-delete, Stream/Download, Rename, Spell check, Group search — सर्व ON/OFF.
- **युजर**: `/rename`, `/setcaption`, `/setthumb` (+del/view), stream/download लिंक.
- **अॅडमिन**: `/stats /logs /broadcast /grpbroadcast /users /chats /ban /unban /banchat /unbanchat /filter /gfilter /delete /deletechannel /deleteall /addpremium /rmpremium /premiumusers /restart`.

## १ लाख+ फाइल्ससाठी डिझाइन
- `tokens` वर MongoDB multikey index + prefix-regex → जलद सर्च; प्रत्येक सर्चला `MAX_RESULTS` (डीफॉल्ट 500) मर्यादा.
- फिल्टर बटणे मेमरीतील निकालांवर चालतात (DB ला पुन्हा क्वेरी नाही).
- `file_unique_id` = `_id` → डुप्लिकेट आपोआप टाळले जातात.
- Atlas free (512 MB) भरले की `DATABASE_URI2…5` + `FEATURE_MULTI_DB` → नवीन फाइल्स पुढच्या DB मध्ये; सर्च सर्व DB मध्ये एकाच वेळी.

## सेटअप
1. `my.telegram.org` वरून `API_ID`, `API_HASH`; @BotFather वरून `BOT_TOKEN`.
2. MongoDB Atlas URI → `DATABASE_URI`.
3. `.env.sample` → `.env` कॉपी करून भरा (`ADMINS`, `FILE_CHANNELS`, `LOG_CHANNEL` ...).
4. बॉटला फाइल चॅनेल, लॉग चॅनेल (आणि Stream साठी `BIN_CHANNEL`) मध्ये **admin** करा.
5. चालवा: `pip install -r requirements.txt && python bot.py`

## चॅनेल इंडेक्सिंग
```
/connect -1001234567890                      # चॅनेल कनेक्ट (नवीन फाइल्स आपोआप)
/index https://t.me/c/1234567890/5000        # शेवटच्या मेसेजची लिंक (जुन्या फाइल्स)
/index -1001234567890 5000 [start_id]
```
किंवा चॅनेलचा शेवटचा मेसेज बॉटला फॉरवर्ड करून त्यावर `/index` reply करा.
> Telegram बॉट्सना चॅनेलचा इतिहास वाचता येत नाही; म्हणून मेसेज-आयडी रेंज वापरली जाते.

## फीचर सेटिंग्ज
- `/settings` मध्ये टॉगल करा. आवश्यक कॉन्फिग नसेल तर बॉट कारण सांगतो (उदा. Stream साठी `URL` + `BIN_CHANNEL`).
- Force-sub: `/addfsub -100…` → settings मध्ये ON. Join-request ON असेल तर रिक्वेस्ट पाठवल्यावरही अॅक्सेस मिळतो; Auto-approve ने आपोआप मंजूर.
- Token verify: `SHORTENER_URL` + `SHORTENER_API` भरा, Shortener + Token verification ON करा.
- Premium: `/addpremium user_id days`. Referral: `REFERRAL_TARGET` मित्र → `REFERRAL_REWARD_DAYS` दिवस.
- Clone: युजर `/clone BOT_TOKEN` पाठवतो; clone बॉटला फाइल चॅनेलमध्ये admin करणे आवश्यक.

## डिप्लॉयमेंट
| प्लॅटफॉर्म | कसे |
|---|---|
| **Docker** | `docker build -t tvbot . && docker run -d --env-file .env -p 8080:8080 tvbot` |
| **Docker Compose** (बॉट + Mongo) | `docker compose up -d --build` |
| **VPS** | `deploy/vps-setup.sh` → `.env` भरा → `deploy/tvserial-bot.service` (systemd) |
| **Heroku** | `app.json` + `heroku.yml` (container stack); Config Vars मध्ये `.env` चे व्हॅल्यू; `URL=https://<app>.herokuapp.com` |
| **Render** | `render.yaml` (Docker Web Service, health check `/health`); env vars भरा; `URL` = Render लिंक |
| **Koyeb** | Dockerfile वरून Web Service, port `8080`, health check `/health`, env vars भरा; `URL` = Koyeb लिंक |

Free प्लॅन्सवर सेवा झोपते — `URL/health` वर UptimeRobot पिंग लावा.

## फाइल रचना
```
bot.py  config.py  database.py  core.py  searchlib.py  utils.py  web.py  clones.py
plugins/ start search index admin settings manual_filters premium user rename stream clone
```

## नोट्स
- Stream लिंक BIN_CHANNEL मधून HTTP Range सपोर्टसह स्ट्रीम होतात (प्लेअरमध्ये seek चालते).
- Clone बॉट्स फाइल `copy_message` ने पाठवतात (file_id बॉट-विशिष्ट असल्याने).
- ऑटो-डिलीट शेड्यूल MongoDB मध्ये साठवले जाते → रिस्टार्टनंतरही चालते.
- `/rename` फाइल सर्व्हरवर डाउनलोड करून पुन्हा अपलोड करते; `MAX_RENAME_SIZE_MB` आणि `MAX_CONCURRENT_RENAMES` ने मर्यादा लावा.
