package com.WaiFox.OneMoreKyra;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;

import androidx.annotation.Nullable;
import androidx.core.app.NotificationCompat;

public class DownloadForegroundService extends Service {
    private static final String CHANNEL_ID = "download_channel_fg";

    @Override
    public void onCreate() {
        super.onCreate();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    "Descargas Activas",
                    NotificationManager.IMPORTANCE_LOW
            );
            channel.setDescription("Mantiene las descargas ejecutandose en segundo plano");
            NotificationManager manager = getSystemService(NotificationManager.class);
            if (manager != null) manager.createNotificationChannel(channel);
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null) {
            boolean stop = intent.getBooleanExtra("stop", false);
            if (stop) {
                stopForeground(true);
                stopSelf();
                return START_NOT_STICKY;
            }

            String title = intent.getStringExtra("title");
            String message = intent.getStringExtra("message");
            int progress = intent.getIntExtra("progress", 0);

            if (title == null) title = "Descargando...";
            if (message == null) message = "";

            Notification notification = new NotificationCompat.Builder(this, CHANNEL_ID)
                    .setSmallIcon(android.R.drawable.stat_sys_download)
                    .setContentTitle(title)
                    .setContentText(message)
                    // avoid using progress < 0 flag for indeterminate here as it may crash if unexpected, use boolean
                    .setProgress(100, Math.max(0, progress), false) 
                    .setOngoing(true)
                    .setPriority(NotificationCompat.PRIORITY_LOW)
                    .build();

            try {
                startForeground(1001, notification);
            } catch (Exception e) {}
        }
        return START_STICKY; // Keeps service alive
    }

    @Nullable
    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
