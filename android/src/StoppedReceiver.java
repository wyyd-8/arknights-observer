package org.arkobserver.mobile;

import android.content.*;

public final class StoppedReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        // Treat the external notification as a hint. Verify with the capture
        // backend when the monitor is visible before changing session ownership.
        if ("com.emanuelef.remote_capture.CaptureStatus".equals(intent.getAction())
                && !intent.getBooleanExtra("running", true)) {
            context.getSharedPreferences("monitor", 0).edit().putBoolean("recheck", true).apply();
            context.stopService(new Intent(context, EnemyOverlayService.class));
        }
    }
}
