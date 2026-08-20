# 👶 Mummy Assistant - Frontend & API Endpoint Integration

هذا هو المجلد الخاص بـ **الواجهة الأمامية (Frontend)** وتكامل **الـ Endpoints** لمشروع **Mummy Assistant (مساعد صحة الأم والطفل)**.

يقوم الفروت إند بالربط المباشر مع خادم الباك إند FastAPI من خلال نقطة النهاية:
* **Primary Endpoint**: `POST http://127.0.0.1:8000/api/chat`
* **Health Check Endpoint**: `GET http://127.0.0.1:8000/health`

---

## 📂 محتويات المجلد (File Structure)

```
frontend/
│
├── index.html                  # واجهة المستخدم الرئيسية (HTML5, RTL/LTR, i18n)
├── css/
│   └── styles.css              # ملف التنسيق الأنيق والـ Theme (Dark/Light System)
├── js/
│   └── app.js                  # التحكم بالواجهة والتواصل مع API الباك إند
├── MummyAssistantClient.java   # كود Java جاهز للربط في حال وجود تطبيق Java/Spring
└── README.md                   # دليل التشغيل والربط
```

---

## 🚀 كيفية التشغيل (How to Run)

### 1. تشغيل الباك إند (FastAPI Backend)
من مجلد الباك إند `d:\mumcare\backend`:
```bash
uvicorn main:app --reload --port 8000
```

### 2. فتح الواجهة الأمامية (Frontend)
يمكنك فتح ملف `index.html` في أي متصفح مباشرة، أو تشغيل Live Server:
```bash
npx serve d:\mumcare\frontend
```
أو ببساطة افتح `index.html` بالضغط المزدوج عليه.

---

## 🔗 تفاصيل الـ Endpoints والربط (API Specification)

### 1. إرسال سؤال للمساعد `POST /api/chat`

**Request Body (JSON)**:
```json
{
  "question": "طفلي يعاني من ارتفاع درجة الحرارة، ماذا أفعل؟",
  "conversation_id": "conv_12345"
}
```

**Response Body (JSON)**:
```json
{
  "answer": "الإجابة المولدة من مساعد الأم...",
  "sources": ["دليل صحة الطفل - وزارة الصحة", "الأكاديمية الأمريكية لطب الأطفال"],
  "conversation_id": "conv_12345",
  "status": "success"
}
```

### 2. فحص حالة الخادم `GET /health`

**Response Body (JSON)**:
```json
{
  "status": "healthy",
  "service": "mummy-assistant-backend"
}
```

---

## ☕ استخدام كود الجافا (Java Integration)

إذا كان لديك تطبيق جافا (مثل Spring Boot أو Java App) وتريد الربط مع الباك إند مباشرة، تم تجهيز ملف `MummyAssistantClient.java`:

```java
MummyAssistantClient client = new MummyAssistantClient("http://127.0.0.1:8000");

// 1. فحص الحالة
boolean isHealthy = client.isHealthy();

// 2. إرسال سؤال والحصول على الـ JSON
String responseJson = client.sendQuestion("ما هي أعراض التسنين؟", "conv_001");
```

---

## ✨ المميزات الرئيسية للواجهة
* **تصميم عصري وجذاب**: يدعم Dark Mode و Light Mode و Glassmorphism بمرونة عالية.
* **دعم لغوي كامل**: تحويل سلس بين العربية (RTL) والأنجليزي (LTR).
* **مؤشر اتصال حي**: فحص تلقائي لحالة خادم الباك إند وإظهار حالة الاتصال (🟢 متصل / 🔴 غير متصل).
* **إرشادات وتفاعلات مدعومة**: قراءة صوتية للإجابة (Text-To-Speech)، إدخال صوتي، نسخ الإجابة بنقرة واحدة، وعرض المراجع الطبية المرجعة من الـ RAG.
