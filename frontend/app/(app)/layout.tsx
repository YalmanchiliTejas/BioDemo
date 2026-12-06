import { DiagnosticShell } from '@/components/diagnostics/DiagnosticShell';

export default function AppLayout({ children }: { children: React.ReactNode }) {
  return <DiagnosticShell>{children}</DiagnosticShell>;
}
