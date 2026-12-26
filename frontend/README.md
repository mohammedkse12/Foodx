# واجهة FoodX (React + Vite)

تطبيق React واحد هو واجهة المنصة الوحيدة، يعمل تحت المسار `/app/` ويقدّمه Flask
من `backend/app/templates/spa.html`. أُزيلت كل صفحات الواجهة القديمة (قوالب Jinja
وملفات CSS/JS القديمة) نهائياً، ولم تعد مساراتها القديمة مثل `/login` موجودة.

## التشغيل

```bash
cd frontend
npm ci
npm run dev      # ثم افتح http://localhost:5173/app/
npm run build    # ينتج الملفات في backend/app/static/react ليقدمها Flask
```

`npm run build` مطلوب قبل تشغيل Flask محلياً، أما Docker فينفذه تلقائياً ضمن
مرحلة بناء الواجهة.

الواجهة متصلة مباشرة بخادم Flask وقاعدة البيانات؛ لا يوجد وضع بيانات وهمية
ولا صور محزومة داخل حزمة الواجهة. شعار المنصة يُقرأ من
`GET /api/site-assets/logo` (جدول `site_assets`)، وصور المنتجات تأتي بروابط
`/api/product-images/<id>` من قاعدة البيانات، وإيصالات الشحن من
`/api/receipts/<id>`.

## المسارات

| المسار | الصفحة |
|---|---|
| `/app/` | الصفحة التعريفية (الرئيسية للجميع) |
| `/app/browse` | تصفح ومقارنة الأسعار (يقبل `?category=ID`) |
| `/app/login` | تسجيل الدخول |
| `/app/merchant/signup` | إنشاء حساب تاجر |
| `/app/factory/signup` | إنشاء حساب مصنع |
| `/app/verify-otp` | التحقق من رمز OTP |
| `/app/cart` | سلة التاجر والدفع |
| `/app/orders` | طلبات التاجر (قيد التطوير) |
| `/app/wallet`, `/app/wallet/topup`, `/app/wallet/topup/:id` | محفظة التاجر والشحن والحالة |
| `/app/account` | حساب التاجر + تسجيل الخروج |
| `/app/factory` | لوحة المصنع (قيد التطوير) |
| `/app/factory/orders` | طلبات المصنع (قيد التطوير) |
| `/app/factory/products` | إدارة منتجات المصنع |
| `/app/factory/wallet` | محفظة المصنع وطلبات السحب |
| `/app/factory/account` | حساب المصنع + تسجيل الخروج |
| `/app/admin/withdrawals` | مراجعة الإدارة لطلبات سحب المصانع (اعتماد / رفض) |
| `/app/admin/account` | حساب المدير + تسجيل الخروج |

## البنية

| الملف | دوره |
|---|---|
| `src/App.jsx` | المسارات وحماية الصفحات بالدور |
| `src/main.jsx` | نقطة الدخول (`BrowserRouter` بمسار أساسي `/app`) |
| `src/api.js` | كل التواصل مع الخادم (Flask JSON API) دون بديل وهمي |
| `src/context/` | `AuthContext` (المستخدم والدور) و`CartContext` (السلة) |
| `src/components/BrandLogo.jsx` | شعار FoodX من قاعدة البيانات (`/api/site-assets/logo`) |
| `src/components/AuthLayout.jsx` | تخطيط صفحات الدخول والتسجيل |
| `src/components/AppLayout.jsx` | الترويسة الموحدة لكل الأدوار (أقسام حسب الدور + شريط سفلي في الجوال) |
| `src/pages/LoginPage.jsx` | تسجيل الدخول |
| `src/pages/MerchantSignupPage.jsx`, `FactorySignupPage.jsx` | إنشاء حساب تاجر / مصنع |
| `src/pages/VerifyOtpPage.jsx` | التحقق من رمز OTP وإعادة الإرسال |
| `src/pages/LandingPage.jsx` | الصفحة التعريفية (الرئيسية `/app/` للجميع) |
| `src/pages/BrowsePage.jsx` | تصفح ومقارنة الأسعار |
| `src/pages/CartPage.jsx` | السلة والدفع الكامل والآجل |
| `src/pages/WalletPage.jsx`, `TopupTransferPage.jsx`, `TopupStatusPage.jsx` | محفظة التاجر: الرصيد، الشحن، الديون، السجل |
| `src/pages/FactoryWalletPage.jsx` | محفظة المصنع وطلبات السحب |
| `src/pages/FactoryProductsPage.jsx` | إدارة منتجات المصنع |
| `src/pages/AdminWithdrawalsPage.jsx` | مراجعة طلبات سحب المصانع (اعتماد أو رفض) |
| `src/pages/AccountPage.jsx` | حسابي + تسجيل الخروج |
| `src/index.css` | ألوان المنصة |

## واجهات الخادم (منفذة وتعمل مع قاعدة البيانات)

المصادقة هي واجهات JSON في Flask (`/api/auth/login`،
`/api/auth/signup/merchant`، `/api/auth/signup/factory`،
`/api/auth/verify-otp`، `/api/auth/resend-otp`، `/api/auth/pending`،
`/api/auth/logout`) إضافة إلى `GET /api/auth/me`.

الواجهة متصلة مباشرة بالخادم الحقيقي (Flask + قاعدة البيانات)، وأُزيلت
المسارات القديمة (`/api/login`، `/api/refresh`، `/api/me`) وكل بيانات
المستخدم الوهمية. الأخطاء تُرجع `{ "message": "...", "code": "..." }`
والواجهة تعرض `message` للمستخدم.

**عامة (بلا تسجيل دخول):**

| الطلب | الرد |
|---|---|
| `GET /api/categories` | `[{ id, name }]` |
| `GET /api/catalog` | منتجات كل المصانع النشطة: `{ id, name, category_id, price, units_per_box, is_available, image_url, factory_id, factory_name }` |
| `GET /api/site-assets/logo` | صورة شعار المنصة من قاعدة البيانات (`site_assets`) |
| `GET /api/product-images/<id>` | صورة المنتج من قاعدة البيانات (`product_images.image_data`) |

رفع المنتجات يستخدم `multipart/form-data` مع الحقول النصية وملف `image`
اختياري (JPG/PNG/WEBP، بحد أقصى 2MB)، ويُخزَّن الملف في قاعدة البيانات.

**المستخدم:** `GET /api/auth/me` يرجع `{ user: { role, ... } }`، والأدوار `merchant` و`Manufacturer` و`Admin`.

**التاجر:**

| الطلب | المدخلات | الرد |
|---|---|---|
| `GET /api/wallet` | | `{ balance, held, has_debt }` — `balance` is available, `held` is frozen |
| `POST /api/orders` | `{ items: [{ product_id, quantity }], payment: "full" \| "deferred" }` | `201` و`{ orders: [{ id, factory_name, total }], paid, remaining }` |
| `POST /api/orders/<id>/accept-delivery` (alias `/accept`) | | تأكيد استلام التاجر: يحرر المبلغ المجمّد للمصنع إلى رصيده المتاح ويرجع تفاصيل الطلب (`status=completed`, `held_amount=0`, `delivered_at`) |

رموز أخطاء الطلب: `PRODUCT_UNAVAILABLE` و`INSUFFICIENT_BALANCE` و`HAS_DEBT`.
المبلغ المدفوع عند الطلب يُحجز في `frozen_balance` للمصنع حتى تأكيد الاستلام.

**المصنع** (منتجاته فقط):

| الطلب | المدخلات | الرد |
|---|---|---|
| `GET /api/products` | | مصفوفة المنتجات |
| `POST /api/products` | `multipart/form-data` | المنتج الجديد |
| `PUT /api/products/<id>` | `multipart/form-data` | المنتج المعدل |
| `PATCH /api/products/<id>/availability` | `{ "is_available": false }` | المنتج المعدل |
| `DELETE /api/products/<id>` | | `204` |

### واجهات المحفظة

**التاجر**

| الطلب | الاستجابة / الشروط |
|---|---|
| `GET /api/wallet` | `{ balance, held, has_debt }` (`balance` متاح و`held` مجمّد للطلبات) |
| `GET /api/wallet/bank-info` | `{ bank, account_name, account_number, note }` |
| `GET /api/wallet/topups` | `[{ id, amount, reference, receipt_name, receipt_url, status, reason, created_at, reviewed_at }]` |
| `POST /api/wallet/topups` (FormData: `amount`, `reference`, `receipt`) | رقم العملية والإيصال إلزاميان (JPG/PNG/WEBP/PDF، بحد أقصى 2MB)؛ يُخزَّن الإيصال في قاعدة البيانات؛ أخطاء: `INVALID_AMOUNT`، `INVALID_REFERENCE`، `INVALID_RECEIPT`، `DUPLICATE_REFERENCE` |
| `GET /api/receipts/<id>` | إيصال الشحن من قاعدة البيانات (لصاحب الطلب أو Admin فقط) |
| `GET /api/wallet/transactions` | `[{ id, type, amount, note, created_at }]` |
| `GET /api/debts` | `[{ id, order_id, factory_name, amount, due_date }]` |
| `POST /api/debts/<id>/pay` | خطأ `INSUFFICIENT_BALANCE`؛ قبل الاستلام يضاف المبلغ إلى `frozen_balance` للمصنع وبعده إلى `balance` |

**المصنع**

| الطلب | الاستجابة / الشروط |
|---|---|
| `GET /api/factory/wallet` | `{ balance, frozen_balance, available, pending_total, bank: { factory_name, account_name, bank_name, account_number } }` حيث `available = balance - pending_total` ولا يشمل الرصيد المجمّد |
| `GET /api/factory/withdrawals` | `[{ id, amount, note, status, reason, created_at, reviewed_at }]` |
| `POST /api/factory/withdrawals` `{ amount, note }` | خطأ: `BANK_INCOMPLETE`، `INVALID_AMOUNT`، `INSUFFICIENT_BALANCE`؛ يُحجز المبلغ من الرصيد المتاح فقط |

كل مستخدم غير Admin (تاجر أو مصنع) يملك محفظة واحدة تُنشأ تلقائياً، بينما لا
يملك Admin أي محفظة. طلب سحب المصنع يبدأ بحالة `pending` ويُخصم المبلغ من
الرصيد فقط بعد اعتماد الإدارة.

**الإدارة**

| الطلب | المدخلات | الاستجابة / الشروط |
|---|---|---|
| `GET /api/admin/topups` | فلتر اختياري `?status=pending\|approved\|rejected` | `[{ id, user_id, username, amount, reference, receipt_name, receipt_url, status, reason, wallet_balance, created_at, reviewed_at }]` |
| `POST /api/admin/topups/<id>/review` | `{ "decision": "approve" \| "reject", "reason": "..." }` | الاعتماد يضيف المبلغ إلى رصيد التاجر المتاح ويسجل عملية `Deposit` بوسيلة `topup`؛ الرفض يتطلب سبباً؛ أخطاء: `INVALID_DECISION`، `REASON_REQUIRED`، `NOT_FOUND`، `ALREADY_REVIEWED`، `WALLET_MISSING`، `INVALID_REASON` |
| `GET /api/admin/withdrawals` | فلتر اختياري `?status=pending\|approved\|rejected` | `[{ id, factory_name, username, amount, note, status, reason, wallet_balance, bank: { account_name, bank_name, account_number }, created_at, reviewed_at }]` |
| `POST /api/admin/withdrawals/<id>/review` | `{ "decision": "approve" \| "reject", "reason": "..." }` | الاعتماد يخصم المبلغ من الرصيد المتاح للمصنع ويسجل تحويلاً بنكياً (`Withdrawal` / `bank_withdrawal`)؛ الرفض يتطلب سبباً ويحرر الحجز؛ أخطاء: `INVALID_DECISION`، `REASON_REQUIRED`، `NOT_FOUND`، `ALREADY_REVIEWED`، `INSUFFICIENT_BALANCE`، `WALLET_MISSING` |

**قواعد يجب أن ينفذها الخادم:** إعادة حساب الأسعار من قاعدة البيانات، الخصم
والتحقق داخل معاملة واحدة، التحقق من الملكية والأدوار في الخادم، وعدم الثقة
بأي مبلغ أو دور يأتي من الواجهة. ترويسة `X-CSRF-TOKEN` تُرسل مع كل طلب يغيّر
البيانات.
