import QtQuick
import Quickshell.Io
import qs.Common

Item {
    property string pluginId: ""
    property var pluginService: null

    IpcHandler {
        target: "we-wallpaper-sync"

        function apply(path: string, screenName: string): string {
            if (!path.startsWith("/") || !path.endsWith(".png"))
                return "ERROR: Expected an absolute PNG path";
            if (SessionData.perMonitorWallpaper) {
                if (SessionData.perModeWallpaper) {
                    SessionData.monitorWallpapersLight = SessionData.writeMonitorWallpaper(SessionData.monitorWallpapersLight, screenName, path);
                    SessionData.monitorWallpapersDark = SessionData.writeMonitorWallpaper(SessionData.monitorWallpapersDark, screenName, path);
                    SessionData.syncWallpaperForCurrentMode();
                }
                SessionData.setMonitorWallpaper(screenName, path);
            } else if (SessionData.perModeWallpaper) {
                SessionData.setWallpaperForMode(path, true);
                SessionData.setWallpaperForMode(path, false);
            } else {
                SessionData.setWallpaper(path);
            }
            SettingsData.set("lockScreenWallpaperPath", path);
            return "SUCCESS";
        }

        function restore(payload: string): string {
            const values = JSON.parse(payload);
            const allowed = ["wallpaperPath", "wallpaperPathLight", "wallpaperPathDark",
                             "monitorWallpapers", "monitorWallpapersLight", "monitorWallpapersDark",
                             "wallpaperCyclingEnabled", "monitorCyclingSettings"];
            for (const key of allowed) {
                if (Object.prototype.hasOwnProperty.call(values, key))
                    SessionData[key] = values[key];
            }
            SessionData.syncWallpaperForCurrentMode();
            SessionData.saveSettings();
            Theme.generateSystemThemesFromCurrentTheme();
            return "SUCCESS";
        }

        function status(): string {
            return JSON.stringify({
                desktop: SessionData.wallpaperPath,
                light: SessionData.wallpaperPathLight,
                dark: SessionData.wallpaperPathDark,
                perMode: SessionData.perModeWallpaper,
                perMonitor: SessionData.perMonitorWallpaper,
                lockScreen: SettingsData.lockScreenWallpaperPath
            });
        }
    }
}
