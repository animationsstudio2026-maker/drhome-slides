import {
  CalendarDays,
  ClipboardList,
  Gauge,
  type LucideIcon,
  Settings,
} from "lucide-react";

export type NavItem = { href: string; label: string; icon: LucideIcon };

export const NAV: NavItem[] = [
  { href: "/", label: "Dashboard", icon: Gauge },
  { href: "/settings", label: "Settings", icon: Settings },
  { href: "/audit", label: "Audit log", icon: ClipboardList },
];

export const COMING_SOON: NavItem[] = [{ href: "#", label: "Calendar", icon: CalendarDays }];
