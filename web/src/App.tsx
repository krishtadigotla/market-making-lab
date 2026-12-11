import { lazy, Suspense } from 'react';
import { Terminal } from './components/Terminal';

const VariantsPage = import.meta.env.DEV ? lazy(() => import('./__gstack_variants/replay-terminal-a21j/Page')) : null;

export function App() {
  if (VariantsPage && location.pathname.startsWith('/__gstack_variants/replay-terminal-a21j')) return <Suspense fallback={null}><VariantsPage /></Suspense>;
  return <Terminal transport="chart" bot="inplace" />;
}
