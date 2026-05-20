import torch
import sys



def print_cuda_info():
    """打印PyTorch和CUDA相关信息"""
    print("=" * 50)
    print("PyTorch & CUDA 信息")
    print("=" * 50)

    # PyTorch 版本
    print(f"PyTorch 版本: {torch.__version__}")

    # CUDA 可用性
    print(f"CUDA 可用: {torch.cuda.is_available()}")

    if torch.cuda.is_available():
        # CUDA 版本
        print(f"CUDA 版本: {torch.version.cuda}")

        # cuDNN 版本
        print(f"cuDNN 版本: {torch.backends.cudnn.version()}")
        print(f"cuDNN 启用: {torch.backends.cudnn.enabled}")

        # GPU 设备数量
        gpu_count = torch.cuda.device_count()
        print(f"GPU 数量: {gpu_count}")

        # 列出每个GPU的信息
        for i in range(gpu_count):
            print(f"\nGPU {i}: {torch.cuda.get_device_name(i)}")
            print(f"  - 内存总量: {torch.cuda.get_device_properties(i).total_memory / 1024 ** 3:.2f} GB")
            print(f"  - 计算能力: {torch.cuda.get_device_capability(i)}")
            print(
                f"  - 主要计算能力: {torch.cuda.get_device_capability(i)[0]}.{torch.cuda.get_device_capability(i)[1]}")

        # 当前设备
        current_device = torch.cuda.current_device()
        print(f"\n当前设备索引: {current_device}")
        print(f"当前设备名称: {torch.cuda.get_device_name(current_device)}")

        # 内存信息
        if gpu_count > 0:
            print(f"\nGPU 内存信息:")
            for i in range(gpu_count):
                print(f"  GPU {i}:")
                print(f"    - 已分配内存: {torch.cuda.memory_allocated(i) / 1024 ** 2:.2f} MB")
                print(f"    - 缓存内存: {torch.cuda.memory_reserved(i) / 1024 ** 2:.2f} MB")
                print(f"    - 最大已分配内存: {torch.cuda.max_memory_allocated(i) / 1024 ** 2:.2f} MB")
                print(f"    - 最大缓存内存: {torch.cuda.max_memory_reserved(i) / 1024 ** 2:.2f} MB")
    else:
        print("\nCUDA 不可用。请检查:")
        print("- 是否安装了支持CUDA的PyTorch版本")
        print("- NVIDIA 驱动程序是否已安装")
        print("- CUDA 工具包是否已安装")
        print("- GPU 是否支持CUDA")

    print("\n其他后端信息:")
    print(f"MPS 可用 (Apple Silicon): {torch.backends.mps.is_available() if hasattr(torch.backends, 'mps') else 'N/A'}")
    print(f"Intel CPU 加速 (oneDNN): {torch.backends.mkldnn.is_available()}")

    print("=" * 50)


def test_cuda():
    """测试CUDA是否正常工作"""
    if torch.cuda.is_available():
        try:
            # 创建一个简单的张量并移动到GPU
            x = torch.randn(3, 3).cuda()
            y = torch.randn(3, 3).cuda()
            z = torch.mm(x, y)

            print("\nCUDA 测试:")
            print("成功创建并计算了GPU张量")
            print(f"计算结果形状: {z.shape}")
            print(f"计算结果在GPU上: {z.is_cuda}")

            # 清理
            del x, y, z
            torch.cuda.empty_cache()

        except Exception as e:
            print(f"\nCUDA 测试失败: {e}")
    else:
        print("\nCUDA 不可用，跳过CUDA测试")


if __name__ == "__main__":
    print_cuda_info()
    test_cuda()