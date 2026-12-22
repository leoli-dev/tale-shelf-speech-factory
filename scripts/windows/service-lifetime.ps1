# Dedicated task hosts only. A Task Scheduler stop must also release the TCP
# listeners, the venv launchers, the GPU worker and its ASR subprocesses.
function Initialize-FactoryServiceLifetime {
    if (-not [Environment]::Is64BitProcess) { throw 'Use a 64-bit PowerShell task host.' }
    if (-not ('TaleShelfFactory.ServiceLifetime' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

namespace TaleShelfFactory {
    public static class ServiceLifetime {
        [DllImport("kernel32.dll", SetLastError=true)]
        static extern IntPtr CreateJobObject(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError=true)]
        static extern bool SetInformationJobObject(IntPtr job, int type, IntPtr info, uint length);
        [DllImport("kernel32.dll", SetLastError=true)]
        static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll")]
        static extern IntPtr GetCurrentProcess();
        [DllImport("kernel32.dll")]
        static extern bool CloseHandle(IntPtr handle);

        // Non-inheritable handle. Windows closes it when the owning host exits,
        // including a forceful stop where PowerShell finally blocks cannot run.
        static IntPtr owner;
        public static void Attach() {
            if (owner != IntPtr.Zero) return;
            var handle = CreateJobObject(IntPtr.Zero, null);
            if (handle == IntPtr.Zero) throw new Win32Exception();
            try {
                // x64 JOBOBJECT_EXTENDED_LIMIT_INFORMATION. The only non-zero
                // field is BasicLimitInformation.LimitFlags at offset 16.
                var bytes = new byte[144];
                const int KillOnJobClose = 0x2000;
                BitConverter.GetBytes(KillOnJobClose).CopyTo(bytes, 16);
                var data = GCHandle.Alloc(bytes, GCHandleType.Pinned);
                try {
                    if (!SetInformationJobObject(handle, 9, data.AddrOfPinnedObject(), (uint)bytes.Length))
                        throw new Win32Exception();
                } finally { data.Free(); }
                if (!AssignProcessToJobObject(handle, GetCurrentProcess())) throw new Win32Exception();
                owner = handle;
            } finally {
                if (owner == IntPtr.Zero) CloseHandle(handle);
            }
        }
    }
}
'@
    }
    [TaleShelfFactory.ServiceLifetime]::Attach()
}
