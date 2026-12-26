import { useCallback, useState } from 'react'
import { api } from '../api.js'
import { formatDate, formatMoney } from '../lib/format.js'
import { useLoad } from '../lib/useLoad.js'
import PageHeading from '../components/PageHeading.jsx'
import StatusBadge from '../components/StatusBadge.jsx'

const fetchAll = () => api.getAdminWithdrawals()

const filters = [
  { value: '', label: 'الكل' },
  { value: 'pending', label: 'قيد المراجعة' },
  { value: 'approved', label: 'معتمدة' },
  { value: 'rejected', label: 'مرفوضة' },
]

function WithdrawalCard({ item, onReviewed }) {
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')

  const review = async (decision) => {
    setError('')
    if (decision === 'reject' && !reason.trim()) {
      setError('أدخل سبب رفض الطلب أولاً.')
      return
    }
    setBusy(decision)
    try {
      await api.reviewWithdrawal(item.id, { decision, reason: reason.trim() })
      await onReviewed()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy('')
    }
  }

  const bank = item.bank || {}

  return (
    <li className="bg-white border border-line rounded-3xl p-5">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="font-extrabold">{item.factory_name}</h3>
          <p className="text-xs text-gray-500" dir="ltr">{item.username}</p>
        </div>
        <StatusBadge status={item.status} />
      </div>

      <dl className="mt-4 grid sm:grid-cols-2 gap-3 text-xs">
        <div className="bg-paper border border-line rounded-2xl p-3">
          <dt className="text-gray-500">المبلغ المطلوب</dt>
          <dd className="font-extrabold text-secondary mt-0.5">{formatMoney(item.amount)}</dd>
        </div>
        <div className="bg-paper border border-line rounded-2xl p-3">
          <dt className="text-gray-500">رصيد المحفظة الحالي</dt>
          <dd className="font-extrabold mt-0.5">{formatMoney(item.wallet_balance)}</dd>
        </div>
        <div className="bg-paper border border-line rounded-2xl p-3 sm:col-span-2 space-y-1.5">
          <div className="flex justify-between gap-3">
            <dt className="text-gray-500">اسم المصنع</dt>
            <dd className="font-bold">{item.factory_name || '—'}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-gray-500">صاحب الحساب</dt>
            <dd className="font-bold">{bank.account_name || '—'}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-gray-500">البنك</dt>
            <dd className="font-bold">{bank.bank_name || '—'}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-gray-500">رقم الحساب</dt>
            <dd dir="ltr" className="font-mono font-bold text-secondary">{bank.account_number || '—'}</dd>
          </div>
        </div>
      </dl>

      {item.note && <p className="text-xs text-gray-600 mt-3">ملاحظة المصنع: {item.note}</p>}
      <p className="text-[11px] text-gray-400 mt-2">تاريخ الطلب: {formatDate(item.created_at)}</p>
      {item.reviewed_at && (
        <p className="text-[11px] text-gray-400">تاريخ المراجعة: {formatDate(item.reviewed_at)}</p>
      )}
      {item.status === 'rejected' && item.reason && (
        <p className="text-xs text-rose-700 font-bold mt-2">سبب الرفض: {item.reason}</p>
      )}
      {item.status === 'approved' && item.reason && (
        <p className="text-xs text-secondary font-bold mt-2">ملاحظة الإدارة: {item.reason}</p>
      )}

      {item.status === 'pending' && (
        <div className="mt-4 pt-4 border-t border-line space-y-3">
          <div>
            <label htmlFor={`reason-${item.id}`} className="block text-xs font-bold text-gray-600 mb-1.5">
              ملاحظة / سبب الرفض (إلزامي عند الرفض)
            </label>
            <input
              id={`reason-${item.id}`}
              type="text"
              maxLength={500}
              value={reason}
              onChange={(e) => { setReason(e.target.value); setError('') }}
              placeholder="مثال: تم التحويل برقم العملية..."
              className="w-full border border-gray-200 rounded-2xl px-4 py-2.5 text-sm outline-none focus:border-secondary"
            />
          </div>
          {error && <p role="alert" className="text-xs font-bold text-rose-600">{error}</p>}
          <div className="grid sm:grid-cols-2 gap-2">
            <button
              type="button"
              onClick={() => review('approve')}
              disabled={Boolean(busy)}
              className="bg-secondary hover:bg-secondary-dark text-white font-extrabold py-3 rounded-2xl text-sm cursor-pointer disabled:opacity-50"
            >
              {busy === 'approve' ? 'جارٍ الاعتماد...' : 'اعتماد وتحويل المبلغ'}
            </button>
            <button
              type="button"
              onClick={() => review('reject')}
              disabled={Boolean(busy)}
              className="border border-rose-200 text-rose-700 hover:bg-rose-50 font-extrabold py-3 rounded-2xl text-sm cursor-pointer disabled:opacity-50"
            >
              {busy === 'reject' ? 'جارٍ الرفض...' : 'رفض الطلب'}
            </button>
          </div>
          <p className="text-[11px] leading-5 text-gray-500">
            عند الاعتماد يُخصم المبلغ من محفظة المصنع كعملية سحب مكتملة بعد تحويله يدوياً إلى الحساب البنكي المسجل.
          </p>
        </div>
      )}
    </li>
  )
}

// مراجعة الإدارة لطلبات سحب أرباح المصانع (اعتماد أو رفض)
export default function AdminWithdrawalsPage() {
  const [filter, setFilter] = useState('')
  const load = useLoad(useCallback(fetchAll, []))
  const all = load.data ?? []
  const items = all.filter((item) => !filter || item.status === filter)
  const pendingCount = all.filter((item) => item.status === 'pending').length

  return (
    <div className="max-w-4xl mx-auto space-y-6">
      <PageHeading
        title="طلبات سحب المصانع"
        text="راجع طلبات سحب أرباح المصانع واعتمد التحويل أو ارفض الطلب مع ذكر السبب."
      />

      {load.error && (
        <p role="alert" className="text-sm text-rose-700">
          {load.error}{' '}
          <button onClick={load.reload} className="underline font-bold cursor-pointer">إعادة المحاولة</button>
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-2">
          {filters.map((option) => (
            <button
              key={option.value}
              type="button"
              onClick={() => setFilter(option.value)}
              className={`text-xs font-bold px-3.5 py-2 rounded-xl cursor-pointer ${
                filter === option.value
                  ? 'bg-secondary text-white'
                  : 'bg-white border border-line text-gray-600 hover:bg-sand'
              }`}
            >
              {option.label}
              {option.value === 'pending' && pendingCount > 0 ? ` (${pendingCount})` : ''}
            </button>
          ))}
        </div>
        <button
          onClick={load.reload}
          className="text-xs text-secondary font-bold hover:underline cursor-pointer"
        >
          تحديث
        </button>
      </div>

      {load.loading && !load.data ? (
        <p className="text-center text-sm text-gray-500 py-12">جارٍ تحميل الطلبات...</p>
      ) : items.length === 0 ? (
        <p className="rounded-3xl border border-dashed border-line p-10 text-center text-sm text-gray-500">
          {filter ? 'لا توجد طلبات في هذه الحالة.' : 'لا توجد طلبات سحب حتى الآن.'}
        </p>
      ) : (
        <ul className="space-y-4">
          {items.map((item) => (
            <WithdrawalCard key={item.id} item={item} onReviewed={load.reload} />
          ))}
        </ul>
      )}
    </div>
  )
}
