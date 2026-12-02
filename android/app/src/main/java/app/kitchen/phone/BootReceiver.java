package app.kitchen.phone;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Starts listening again after the phone restarts or the app is updated. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        if (new Store(c).paired()) {
            try {
                ListenService.start(c);
            } catch (RuntimeException ignored) {
                // Android may refuse to start it in the background; opening the app starts it.
            }
        }
    }
}
