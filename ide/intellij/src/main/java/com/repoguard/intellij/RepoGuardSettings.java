package com.repoguard.intellij;

import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.components.PersistentStateComponent;
import com.intellij.openapi.components.State;
import com.intellij.openapi.components.Storage;
import org.jetbrains.annotations.NotNull;
import org.jetbrains.annotations.Nullable;

/** Persisted plugin settings: descriptor path or optional loopback host/port/token. */
@State(name = "RepoGuardSettings", storages = @Storage("repoguard.xml"))
public final class RepoGuardSettings implements PersistentStateComponent<RepoGuardSettings.State> {
    public static final class State {
        public String bridgeFile = "";
        public String host = "";
        public int port = 0;
        public String token = "";
        public boolean autoConnect = true;
    }

    private State state = new State();

    public static RepoGuardSettings getInstance() {
        return ApplicationManager.getApplication().getService(RepoGuardSettings.class);
    }

    @Override
    public @Nullable State getState() {
        return state;
    }

    @Override
    public void loadState(@NotNull State state) {
        this.state = state == null ? new State() : state;
    }
}
