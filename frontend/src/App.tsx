import { lazy, Suspense } from 'react'
import { Link, Route, Routes } from 'react-router-dom'
import { Layout } from './components/Layout'
import { Loading } from './components/StatePanel'
import { tr } from './i18n'
import { workspacePages } from './workspace'
import { LearningLanguage } from './learning/LearningLanguage'

const LearningChapter = lazy(() => import('./pages/LearningChapter').then(m => ({ default: m.LearningChapter })))
const LearningConceptDetail = lazy(() => import('./pages/LearningConceptDetail').then(m => ({ default: m.LearningConceptDetail })))
const ExecutionLab = lazy(() => import('./pages/ExecutionLab'))

export default function App() {
  return <Layout><Suspense fallback={<Loading label={tr('加载研究模块…')} />}>
    <Routes>
      {workspacePages.map(({ to, page: Page }) => <Route key={to} path={to}
        element={to === '/learn' ? <LearningLanguage><Page /></LearningLanguage> : <Page />} />)}
      <Route path="/learn/:chapterId" element={<LearningLanguage><LearningChapter /></LearningLanguage>} />
      <Route path="/learn/:chapterId/concepts/:conceptIndex" element={<LearningLanguage><LearningConceptDetail /></LearningLanguage>} />
      <Route path="/learn/labs/execution-audit" element={<ExecutionLab />} />
      <Route path="*" element={<section className="panel field-guide"><h1>404 · {tr('页面不存在')}</h1>
        <Link className="button" to="/">{tr('研究总览')}</Link></section>} />
    </Routes>
  </Suspense></Layout>
}
