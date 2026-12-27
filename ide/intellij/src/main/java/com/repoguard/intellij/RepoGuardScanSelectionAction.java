package com.repoguard.intellij;

import com.intellij.openapi.actionSystem.AnAction;
import com.intellij.openapi.actionSystem.AnActionEvent;
import com.intellij.openapi.project.Project;

/** Explicit user-triggered scan of the selected line range in the current editor. */
public final class RepoGuardScanSelectionAction extends AnAction {
    @Override
    public void actionPerformed(AnActionEvent event) {
        Project project = event.getProject();
        if (project == null) {
            return;
        }
        project.getService(RepoGuardService.class).scanSelection();
    }
}
