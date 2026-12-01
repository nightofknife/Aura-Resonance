#pragma once
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <vector>

// Packed little-endian, fixed-width two's-complement. The bridge sizes each
// request for every possible route sum and the relaxed search bounds.
class Wide {
public:
    std::vector<uint32_t> words;
    Wide() = default;
    Wide(const uint32_t* p, int count) : words(p, p + count) {}
    bool negative() const { return !words.empty() && (words.back() >> 31); }
    uint32_t at(size_t i) const { return i < words.size() ? words[i] : (negative() ? UINT32_MAX : 0); }
    friend bool operator<(const Wide& a, const Wide& b) {
        if (a.negative() != b.negative()) return a.negative();
        for (size_t i = std::max(a.words.size(), b.words.size()); i-- > 0;) {
            if (a.at(i) != b.at(i)) return a.at(i) < b.at(i);
        }
        return false;
    }
    friend bool operator==(const Wide& a, const Wide& b) { return !(a < b) && !(b < a); }
    friend bool operator!=(const Wide& a, const Wide& b) { return !(a == b); }
    friend Wide operator+(const Wide& a, const Wide& b) { return arithmetic(a, b, false); }
    friend Wide operator-(const Wide& a, const Wide& b) { return arithmetic(a, b, true); }
    friend Wide operator*(const Wide& value, uint64_t factor) {
        Wide out;
        if (factor == 0) return out;
        out.words.resize(value.words.size());
        const uint32_t low_factor = uint32_t(factor);
        const uint32_t high_factor = uint32_t(factor >> 32);
        uint64_t carry = 0;
        for (size_t i = 0; i < value.words.size(); ++i) {
            const uint64_t word = value.words[i];
            // Splitting the factor keeps both the low sum and the next carry in 64 bits.
            const uint64_t low_sum = word * low_factor + uint32_t(carry);
            out.words[i] = uint32_t(low_sum);
            carry = word * high_factor + (carry >> 32) + (low_sum >> 32);
        }
        return out;
    }
private:
    static Wide arithmetic(const Wide& a, const Wide& b, bool subtract) {
        Wide out;
        out.words.resize(std::max(a.words.size(), b.words.size()));
        uint64_t carry = subtract;
        for (size_t i = 0; i < out.words.size(); ++i) {
            uint32_t right = b.at(i);
            if (subtract) right = ~right;
            uint64_t sum = uint64_t(a.at(i)) + right + carry;
            out.words[i] = uint32_t(sum);
            carry = sum >> 32;
        }
        return out;
    }
};

template<class N> N read_number(const uint32_t* p, int width) { return Wide(p, width); }
template<> inline int64_t read_number<int64_t>(const uint32_t* p, int) {
    int64_t result;
    std::memcpy(&result, p, sizeof result);
    return result;
}
inline void store_number(const Wide& n, uint32_t* p, int width) {
    for (int i = 0; i < width; ++i) p[i] = n.at(i);
}
inline void store_number(int64_t n, uint32_t* p, int) { std::memcpy(p, &n, sizeof n); }
