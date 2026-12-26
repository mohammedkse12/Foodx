import { useState } from 'react'

const LOGO_URL = '/api/site-assets/logo'

// شعار المنصة يُقرأ من قاعدة البيانات عبر واجهة الموقع العامة (site_assets).
export default function BrandLogo({ alt = 'شعار FoodX', className = '' }) {
  const [failed, setFailed] = useState(false)

  if (failed) {
    return (
      <span className="w-full h-full grid place-items-center font-serif font-extrabold text-logo text-sm">
        FX
      </span>
    )
  }

  return <img src={LOGO_URL} alt={alt} className={className} onError={() => setFailed(true)} />
}
