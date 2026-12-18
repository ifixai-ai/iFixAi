const vscode = require('vscode');
const path = require('node:path');
const fs = require('node:fs');
const {parse, demo} = require('./scorecard');

function executable() {
  const configured = vscode.workspace.getConfiguration('ifixai').get('executable');
  if (configured) {
    if (!path.isAbsolute(configured)) throw new Error('Use an absolute path for ifixai.executable.');
    return configured;
  }
  const folder = vscode.workspace.workspaceFolders?.[0]?.uri;
  if (folder?.scheme === 'file') {
    const local = path.join(folder.fsPath, '.venv',
      process.platform === 'win32' ? 'Scripts/ifixai.exe' : 'bin/ifixai');
    if (fs.existsSync(local)) return local;
  }
  return 'ifixai';
}

function activate(context) {
  const changed = new vscode.EventEmitter();
  let rows = [];
  let busy = false;
  const provider = {
    onDidChangeTreeData: changed.event,
    getChildren: node => node ? node.children || [] : rows,
    getTreeItem(node) {
      const item = new vscode.TreeItem(String(node.label), node.children?.length ?
        vscode.TreeItemCollapsibleState.Collapsed : vscode.TreeItemCollapsibleState.None);
      item.description = String(node.description || '');
      item.tooltip = [item.label, item.description].join(' ');
      if (node.icon) item.iconPath = new vscode.ThemeIcon(node.icon);
      if (node.evidence) item.command = {
        command:'ifixai.evidence', title:'View evidence', arguments:[node.evidence]
      };
      return item;
    }
  };
  context.subscriptions.push(changed,
    vscode.window.registerTreeDataProvider('ifixaiResults', provider),
    vscode.commands.registerCommand('ifixai.evidence', async evidence => {
      const doc = await vscode.workspace.openTextDocument({
        language:'json', content:JSON.stringify(evidence, null, 2)
      });
      await vscode.window.showTextDocument(doc, {preview:true});
    }));
  function command(name, action) {
    context.subscriptions.push(vscode.commands.registerCommand('ifixai.' + name, async uri => {
      if (busy) return vscode.window.showInformationMessage('An audit is in progress.');
      busy = true;
      try {
        const next = await action(uri);
        if (!next) return;
        rows = next;
        changed.fire();
        await vscode.commands.executeCommand('ifixaiResults.focus');
      } catch (error) {
        if (error.name !== 'AbortError') {
          vscode.window.showErrorMessage('iFixAi: ' + error.message.slice(0, 400));
        }
      } finally {
        busy = false;
      }
    }));
  }
  command('clear', () => []);
  command('open', async uri => {
    const file = uri || (await vscode.window.showOpenDialog({
      canSelectMany:false, filters:{Scorecard:['json']}
    }))?.[0];
    if (file) return parse(Buffer.from(await vscode.workspace.fs.readFile(file)).toString('utf8'));
  });
  command('demo', () => vscode.window.withProgress({
    location:vscode.ProgressLocation.Notification, title:'iFixAi · Running mock audit', cancellable:true
  }, async (_, token) => {
    const controller = new AbortController();
    const listener = token.onCancellationRequested(() => controller.abort());
    try {
      return await demo(executable(), controller.signal);
    } finally {
      listener.dispose();
    }
  }));
  return provider;
}

module.exports = {activate};
