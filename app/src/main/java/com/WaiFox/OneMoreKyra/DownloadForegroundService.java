package com.WaiFox.OneMoreKyra;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

import androidx.annotation.Nullable;
import androidx.core.app.NotificationCompat;

public class DownloadForegroundService extends Service {
    private static final String CHANNEL_ID = "download_channel_fg";
    private static final int NOTIFICATION_ID = 1001;
    /** La notificacion pide cancelar; MainActivity lo recibe y avisa a la UI. */
    public static final String ACTION_CANCEL = "com.WaiFox.OneMoreKyra.ACTION_CANCEL_DOWNLOAD";

    @Override
    public void onCreate() {
        super.onCreate();
        // minSdk 26: el canal siempre existe en Android 8+.
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID,
                "Descargas Activas",
                NotificationManager.IMPORTANCE_LOW
        );
        channel.setDescription("Mantiene las descargas ejecutandose en segundo plano");
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager != null) manager.createNotificationChannel(channel);
    }

    private Notification buildNotification(String title, String message, int progress) {
        Intent openIntent = new Intent(this, MainActivity.class);
        openIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent openPending = PendingIntent.getActivity(
                this, 0, openIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        Intent cancelIntent = new Intent(this, DownloadForegroundService.class);
        cancelIntent.setAction(ACTION_CANCEL);
        PendingIntent cancelPending = PendingIntent.getService(
                this, 1, cancelIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        return new NotificationCompat.Builder(this, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle(title)
                .setContentText(message)
                .setProgress(100, Math.max(0, Math.min(100, progress)), false)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setCategory(NotificationCompat.CATEGORY_SERVICE)
                .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
                .setPriority(NotificationCompat.PRIORITY_LOW)
                .setContentIntent(openPending)
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Cancelar", cancelPending)
                .build();
    }

    private void startForegroundCompat(Notification notification) {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIFICATION_ID, notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            } else {
                startForeground(NOTIFICATION_ID, notification);
            }
        } catch (Exception ignored) {
            // Sin permiso de notificaciones o arranque en segundo plano denegado:
            // la descarga sigue en el proceso; no tumbar la app por la notificacion.
        }
    }

    private void stopNow() {
        try {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } catch (Exception ignored) {
        }
        stopSelf();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        // START_NOT_STICKY: si el sistema mata el proceso no debe recrear el
        // servicio sin descarga detras (con intent nulo no habia startForeground
        // y Android 12+ lo castiga). La descarga vive en el proceso de la app.
        if (intent == null) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (ACTION_CANCEL.equals(intent.getAction())) {
            Intent broadcast = new Intent(ACTION_CANCEL);
            broadcast.setPackage(getPackageName());
            sendBroadcast(broadcast);
            stopNow();
            return START_NOT_STICKY;
        }
        if (intent.getBooleanExtra("stop", false)) {
            // Arrancado con startForegroundService: hay que pasar por
            // startForeground antes de parar o Android 12+ lanza
            // ForegroundServiceDidNotStartInTimeException.
            startForegroundCompat(buildNotification("WaiFox", "Descarga finalizada", 100));
            stopNow();
            return START_NOT_STICKY;
        }

        String title = intent.getStringExtra("title");
        String message = intent.getStringExtra("message");
        int progress = intent.getIntExtra("progress", 0);
        if (title == null) title = "Descargando...";
        if (message == null) message = "";
        startForegroundCompat(buildNotification(title, message, progress));
        return START_NOT_STICKY;
    }

    /** Android 15 (targetSdk 35): el FGS dataSync tiene limite de ~6 h/24 h;
     *  al agotarse el sistema llama aqui y hay que parar de inmediato. */
    @Override
    public void onTimeout(int startId, int fgsType) {
        stopNow();
    }

    @Override
    public void onDestroy() {
        try {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } catch (Exception ignored) {
        }
        super.onDestroy();
    }

    @Nullable
    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
