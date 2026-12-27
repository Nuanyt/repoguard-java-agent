package com.repoguard.intellij;

import com.intellij.openapi.actionSystem.AnAction;
import com.intellij.openapi.actionSystem.AnActionEvent;
import com.intellij.openapi.project.Project;
import org.jetbrains.annotations.NotNull;

/** Connects to the local loopback RepoGuard IDE bridge using the runtime descriptor/settings. */
public final class RepoGuardConnectAction extends AnAction {
    @Override
    public void actionPerformed(@NotNull AnActionEvent event) {
        Project project = event.getProject();
        if (project == null) {
            return;
        }
        project.getService(RepoGuardService.class).connect();
    }
}
