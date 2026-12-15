import {
  Activity,
  AppWindow,
  ArrowDownCircle,
  Download,
  Ellipsis,
  Globe,
  History,
  Languages,
  LayoutDashboard,
  Loader2,
  Moon,
  Plus,
  Puzzle,
  RefreshCw,
  Search,
  Settings,
  ShieldCheck,
  Sun,
  Terminal,
  type LucideProps,
} from "lucide-react";

type IconProps = LucideProps & { size?: number };

const base = (props: IconProps) => ({
  size: props.size ?? 16,
  strokeWidth: props.strokeWidth ?? 1.85,
  "aria-hidden": true as const,
  ...props,
});

export function HomeIcon(props: IconProps) {
  return <LayoutDashboard {...base(props)} />;
}

export function LayersIcon(props: IconProps) {
  return <AppWindow {...base(props)} />;
}

export function NetworkIcon(props: IconProps) {
  return <Globe {...base(props)} />;
}

export function PuzzleIcon(props: IconProps) {
  return <Puzzle {...base(props)} />;
}

export function DownloadIcon(props: IconProps) {
  return <Download {...base(props)} />;
}

export function ClockIcon(props: IconProps) {
  return <History {...base(props)} />;
}

export function FontIcon(props: IconProps) {
  return <Languages {...base(props)} />;
}

export function SettingsIcon(props: IconProps) {
  return <Settings {...base(props)} />;
}

export function RefreshIcon(props: IconProps) {
  return <RefreshCw {...base(props)} />;
}

export function SpinnerIcon(props: IconProps) {
  return <Loader2 {...base(props)} />;
}

export function UpdateIcon(props: IconProps) {
  return <ArrowDownCircle {...base(props)} />;
}

export function SunIcon(props: IconProps) {
  return <Sun {...base(props)} />;
}

export function MoonIcon(props: IconProps) {
  return <Moon {...base(props)} />;
}

export function SearchIcon(props: IconProps) {
  return <Search {...base(props)} />;
}

export function PlusIcon(props: IconProps) {
  return <Plus {...base(props)} />;
}

export function MoreIcon(props: IconProps) {
  return <Ellipsis {...base(props)} />;
}

export function ActivityIcon(props: IconProps) {
  return <Activity {...base(props)} />;
}

export function CheckShieldIcon(props: IconProps) {
  return <ShieldCheck {...base(props)} />;
}

export function OsIcon({ os, size = 14 }: { os: string; size?: number }) {
  if (os === "windows") {
    return (
      <svg width={size} height={size} viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
        <path d="M1.5 2.7 7.3 1.9v5.4H1.5V2.7Zm6.7-.9L14.5 1v6.3H8.2V1.8ZM1.5 8.2h5.8v5.4l-5.8-.8V8.2Zm6.7 0h6.3V15l-6.3-.9V8.2Z" />
      </svg>
    );
  }
  if (os === "macos") {
    return (
      <svg width={size} height={size} viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
        <path d="M11.6 8.5c0-1.6 1.3-2.4 1.4-2.5-.8-1.1-2-1.3-2.4-1.3-1-.1-2 .6-2.5.6-.5 0-1.3-.6-2.2-.6-1.1 0-2.2.7-2.8 1.7-1.2 2-.3 5 .8 6.6.6.8 1.2 1.6 2.1 1.6.8 0 1.2-.5 2.2-.5s1.3.5 2.2.5c.9 0 1.5-.8 2-1.6.6-.9.9-1.8.9-1.8 0 0-1.7-.7-1.7-2.7ZM10 3.6c.5-.6.8-1.4.7-2.1-.7 0-1.5.5-2 1-.4.5-.8 1.3-.7 2.1.8.1 1.5-.4 2-1Z" />
      </svg>
    );
  }
  return <Terminal size={size} strokeWidth={1.85} aria-hidden="true" />;
}
