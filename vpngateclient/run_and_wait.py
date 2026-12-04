import subprocess, sys
exe = 'C:/Tools2/freesub/vpngateclient/dist/AuraApp/AuraApp.exe'
cwd = 'C:/Tools2/freesub/vpngateclient/dist/AuraApp'
p = subprocess.Popen([exe], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
out, err = p.communicate()
print('RETURN CODE:', p.returncode)
print('STDOUT:', out.decode('gbk', 'ignore'))
print('STDERR:', err.decode('gbk', 'ignore'))
