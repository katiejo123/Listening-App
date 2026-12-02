package app.kitchen.phone;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Handler;
import android.os.Looper;
import android.widget.Toast;

import org.json.JSONObject;

/** A button on a notification was pressed (Add it, Skip, Misheard, It wasn't me). */
public class ActionReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        final long id = i.getLongExtra("id", -1);
        final String action = i.getStringExtra("action");
        if (id < 0 || action == null) return;
        final Context app = c.getApplicationContext();
        final PendingResult pr = goAsync();
        new Thread(() -> {
            String msg;
            try {
                JSONObject r = Api.act(new Store(app), id, action, null);
                msg = r.optString("message", r.optBoolean("ok") ? "Done." : "That didn't work.");
                if (r.optBoolean("ok") || msg.contains("already") || msg.contains("gone")) Notifs.cancel(app, id);
            } catch (Exception e) {
                msg = "Couldn't reach your computer. Try again in a moment.";
            }
            final String shown = msg;
            new Handler(Looper.getMainLooper()).post(() -> Toast.makeText(app, shown, Toast.LENGTH_SHORT).show());
            pr.finish();
        }).start();
    }
}
