package app.kitchen.phone;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;

import org.json.JSONArray;
import org.json.JSONObject;

/** Builds the notifications, including the Add it / Skip / Misheard buttons. */
final class Notifs {
    static final String CH_MESSAGES = "messages";
    static final String CH_APPROVALS = "approvals";
    static final String CH_STATUS = "status";
    static final int STATUS_ID = 1;

    private Notifs() {}

    static void channels(Context c) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CH_MESSAGES, "Suggestions", NotificationManager.IMPORTANCE_DEFAULT));
        NotificationChannel a = new NotificationChannel(CH_APPROVALS, "Approvals", NotificationManager.IMPORTANCE_HIGH);
        a.setDescription("Requests to unlock a door or open the garage that need your PIN");
        nm.createNotificationChannel(a);
        NotificationChannel s = new NotificationChannel(CH_STATUS, "Connection", NotificationManager.IMPORTANCE_MIN);
        s.setDescription("Shows that the app is waiting for messages from your computer");
        nm.createNotificationChannel(s);
    }

    static Notification status(Context c, String text) {
        Intent open = new Intent(c, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(c, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(c, CH_STATUS).setSmallIcon(R.drawable.ic_stat).setContentTitle("Kitchen")
                .setContentText(text).setContentIntent(pi).setOngoing(true).setShowWhen(false).build();
    }

    static void show(Context c, JSONObject m) {
        long id = m.optLong("id");
        String kind = m.optString("kind");
        boolean approval = "approval".equals(kind);
        Notification.Builder b = new Notification.Builder(c, approval ? CH_APPROVALS : CH_MESSAGES)
                .setSmallIcon(R.drawable.ic_stat).setContentTitle(m.optString("title")).setContentText(m.optString("body"))
                .setStyle(new Notification.BigTextStyle().bigText(m.optString("body")))
                .setAutoCancel(true).setCategory(approval ? Notification.CATEGORY_ALARM : Notification.CATEGORY_MESSAGE)
                .setVisibility(approval ? Notification.VISIBILITY_PRIVATE : Notification.VISIBILITY_PRIVATE);
        double expires = m.optDouble("expires", 0);
        if (expires > 0) b.setTimeoutAfter(Math.max(1000, (long) (expires * 1000) - System.currentTimeMillis()));
        Intent open = new Intent(c, approval ? ApprovalActivity.class : MainActivity.class).putExtra("id", id);
        b.setContentIntent(PendingIntent.getActivity(c, (int) (id * 8), open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        JSONArray acts = m.optJSONArray("actions");
        for (int i = 0; acts != null && i < acts.length() && i < 3; i++) {
            JSONObject a = acts.optJSONObject(i);
            if (a == null) continue;
            String act = a.optString("id");
            PendingIntent pi;
            if (approval && "approve".equals(act)) {
                pi = PendingIntent.getActivity(c, (int) (id * 8 + i + 1), open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            } else {
                Intent r = new Intent(c, ActionReceiver.class).putExtra("id", id).putExtra("action", act);
                pi = PendingIntent.getBroadcast(c, (int) (id * 8 + i + 1), r, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            }
            b.addAction(new Notification.Action.Builder(null, a.optString("label", act), pi).build());
        }
        c.getSystemService(NotificationManager.class).notify((int) id + 100, b.build());
    }

    static void cancel(Context c, long id) {
        c.getSystemService(NotificationManager.class).cancel((int) id + 100);
    }
}
