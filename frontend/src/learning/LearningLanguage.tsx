import { lazy, type ReactNode } from 'react'
import { useI18n } from '../i18n'
import { registerDictionary } from './localizeLearning'

type Props = { children: ReactNode }
const Ready = ({ children }: Props) => <>{children}</>
const English = lazy(async () => {
  registerDictionary('en', (await import('../i18n/learning.en.json')).default)
  return { default: Ready }
})
const Japanese = lazy(async () => {
  registerDictionary('ja', (await import('../i18n/learning.ja.json')).default)
  return { default: Ready }
})

export function LearningLanguage({ children }: Props) {
  const { language } = useI18n()
  const Dictionary = language === 'en' ? English : language === 'ja' ? Japanese : Ready
  return <Dictionary>{children}</Dictionary>
}
