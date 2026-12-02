package app.kitchen.phone;

import android.app.NotificationManager;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

import org.json.JSONArray;
import org.json.JSONObject;

/** Holds one connection open to your computer and shows each message as it arrives. */
public class ListenService extends Service {
    private volatile boolean running;
    private Thread loop;

    static void start(Context c) {
        c.startForegroundService(new Intent(c, ListenService.class));
    }

    static void stop(Context c) {
        c.stopService(new Intent(c, ListenService.class));
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Notifs.channels(this);
        Store s = new Store(this);
        if (!s.paired()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(Notifs.STATUS_ID, Notifs.status(this, "Waiting for the kitchen"), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else {
            startForeground(Notifs.STATUS_ID, Notifs.status(this, "Waiting for the kitchen"));
        }
        if (loop == null || !loop.isAlive()) {
            running = true;
            loop = new Thread(this::run, "kitchen-listen");
            loop.start();
        }
        return START_STICKY;
    }

    private void status(String text) {
        getSystemService(NotificationManager.class).notify(Notifs.STATUS_ID, Notifs.status(this, text));
    }

    private void run() {
        Store s = new Store(this);
        int fails = 0;
        while (running && s.paired()) {
            try {
                JSONObject r = Api.messages(s, s.since(), 25);
                s.markOk();
                if (fails > 0) status("Waiting for the kitchen");
                fails = 0;
                JSONArray ms = r.optJSONArray("messages");
                long top = s.since();
                for (int i = 0; ms != null && i < ms.length(); i++) {
                    JSONObject m = ms.getJSONObject(i);
                    top = Math.max(top, m.optLong("id"));
                    double exp = m.optDouble("expires", 0);
                    if (exp > 0 && exp * 1000 < System.currentTimeMillis()) continue;
                    s.remember(m);
                    Notifs.show(this, m);
                }
                if (top != s.since()) s.setSince(top);
            } catch (Api.Unauthorized e) {
                s.unpair();
                status("This phone was removed. Open the app to pair it again.");
                break;
            } catch (Exception e) {
                fails++;
                if (fails == 3) status("Can't reach your computer. Is Tailscale on?");
                try {
                    Thread.sleep(Math.min(60, 2L << Math.min(fails, 5)) * 1000);
                } catch (InterruptedException ie) {
                    break;
                }
            }
        }
        if (!s.paired()) stopForeground(STOP_FOREGROUND_DETACH);
        if (!s.paired()) stopSelf();
    }

    @Override
    public void onDestroy() {
        running = false;
        if (loop != null) loop.interrupt();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }
}
